"""Order confirmation email notification configuration, trade-card rendering, and SMTP delivery."""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import logging
import re
import smtplib
import ssl
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from email.utils import formataddr
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select

from .models import AuditEvent, EmailNotificationSettings

logger = logging.getLogger('sxbet.email')

ORDER_EMAIL_SUBJECT = 'SXBet Sports 下单通知：已提交比赛投注'
TEST_EMAIL_SUBJECT = '[测试] ' + ORDER_EMAIL_SUBJECT

_TZ_UTC8 = ZoneInfo('Asia/Shanghai')
_EMAIL_RE = re.compile(r'^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$')
_SECURITY_MODES = ('ssl', 'starttls', 'none')
_SMTP_TIMEOUT_SECONDS = 15

_SINGLE_STATE_LABELS = {
    'submitting': '提交中',
    'pending': '已挂单，待成交',
    'partially_filled': '部分成交',
    'filled': '全部成交',
    'rejected': '已拒绝',
    'cancelled': '已撤单',
    'expired': '已过期',
    'unknown': '结果未知',
}

_PARLAY_STATE_LABELS = {
    'requesting': '询价中',
    'quoted': '已报价，未确认成交',
    'accepting': '确认中',
    'executing': '执行中，未确认成交',
    'confirmed': '已确认',
    'expired': '报价已过期',
    'rejected': '已拒绝',
    'failed': '未成交',
    'unknown': '结果未知',
}


class EmailConfigError(ValueError):
    """Raised when email notification configuration is invalid."""


@dataclass(slots=True)
class EmailRuntimeConfig:
    enabled: bool
    recipients: list[str]
    smtp_host: str
    smtp_port: int
    smtp_security: str
    smtp_username: str | None
    smtp_password: str | None
    from_email: str
    from_name: str | None


def _fernet_for(auth_secret: str) -> Fernet:
    if not auth_secret:
        raise ValueError('auth_secret must not be empty')
    derived = hmac.new(auth_secret.encode('utf-8'), b'sxbet:email:fernet:v1', hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt_smtp_password(auth_secret: str, plaintext: str) -> str:
    token = _fernet_for(auth_secret).encrypt(plaintext.encode('utf-8')).decode('ascii')
    return 'fernet:' + token


def decrypt_smtp_password(auth_secret: str, token: str) -> str:
    if not token or not token.startswith('fernet:'):
        raise ValueError('unsupported encrypted secret format')
    raw = token[7:].encode('ascii')
    try:
        return _fernet_for(auth_secret).decrypt(raw).decode('utf-8')
    except InvalidToken as exc:
        raise ValueError('secret authentication failed') from exc


def _has_crlf(value: str) -> bool:
    return '\r' in value or '\n' in value


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def parse_recipients(raw: str | None) -> list[str]:
    cleaned = _clean_optional(raw)
    if cleaned is None:
        return []
    if _has_crlf(cleaned):
        raise EmailConfigError('收件人邮箱包含非法换行符')
    parts = [part.strip() for part in re.split(r'[,;]', cleaned)]
    recipients = [part for part in parts if part]
    if not recipients:
        raise EmailConfigError('请填写有效的收件人邮箱地址')
    for addr in recipients:
        if not _EMAIL_RE.fullmatch(addr) or len(addr) > 254:
            raise EmailConfigError(f'收件人邮箱格式无效：{addr}')
    return recipients


def validate_email_config(
    *,
    enabled: bool,
    recipient_email: str | None,
    smtp_host: str | None,
    smtp_port: int,
    smtp_security: str,
    smtp_username: str | None,
    smtp_password: str | None,
    from_email: str | None,
    from_name: str | None,
    require_complete: bool | None = None,
) -> dict:
    recipients = parse_recipients(recipient_email)
    host = _clean_optional(smtp_host)
    username = _clean_optional(smtp_username)
    sender = _clean_optional(from_email)
    sender_name = _clean_optional(from_name)

    if smtp_security not in _SECURITY_MODES:
        raise EmailConfigError('SMTP 加密方式无效')
    if not isinstance(smtp_port, int) or isinstance(smtp_port, bool) or not 1 <= smtp_port <= 65535:
        raise EmailConfigError('SMTP 端口必须在 1 到 65535 之间')
    if host is not None and (any(ch.isspace() or ord(ch) < 32 for ch in host) or len(host) > 255):
        raise EmailConfigError('SMTP 服务器地址格式无效')
    if username is not None and _has_crlf(username):
        raise EmailConfigError('SMTP 用户名包含非法字符')
    if sender is not None and (_has_crlf(sender) or not _EMAIL_RE.fullmatch(sender) or len(sender) > 254):
        raise EmailConfigError('发件人邮箱格式无效')
    if sender_name is not None and (_has_crlf(sender_name) or len(sender_name) > 120):
        raise EmailConfigError('发件人名称无效')

    effective_from = sender or (username if username and _EMAIL_RE.fullmatch(username) else None)
    must_complete = enabled if require_complete is None else require_complete
    if must_complete:
        if not recipients:
            raise EmailConfigError('启用邮件通知时必须填写至少一个收件人邮箱')
        if not host:
            raise EmailConfigError('启用邮件通知时必须填写 SMTP 服务器地址')
        if not effective_from:
            raise EmailConfigError('请填写发件人邮箱，或使用邮箱地址作为 SMTP 用户名')

    return {
        'enabled': bool(enabled),
        'recipients': recipients,
        'recipient_email': ', '.join(recipients) if recipients else None,
        'smtp_host': host,
        'smtp_port': smtp_port,
        'smtp_security': smtp_security,
        'smtp_username': username,
        'smtp_password': smtp_password if smtp_password else None,
        'from_email': sender,
        'effective_from': effective_from,
        'from_name': sender_name,
    }


def public_email_settings(row: EmailNotificationSettings | None) -> dict:
    if row is None:
        return {
            'enabled': False,
            'recipient_email': '',
            'smtp_host': '',
            'smtp_port': 465,
            'smtp_security': 'ssl',
            'smtp_username': '',
            'smtp_password_configured': False,
            'from_email': '',
            'from_name': 'SXBet Sports',
            'subject': ORDER_EMAIL_SUBJECT,
        }
    return {
        'enabled': bool(row.enabled),
        'recipient_email': row.recipient_email or '',
        'smtp_host': row.smtp_host or '',
        'smtp_port': int(row.smtp_port or 465),
        'smtp_security': row.smtp_security or 'ssl',
        'smtp_username': row.smtp_username or '',
        'smtp_password_configured': bool(row.smtp_password_enc),
        'from_email': row.from_email or '',
        'from_name': row.from_name or 'SXBet Sports',
        'subject': ORDER_EMAIL_SUBJECT,
    }


def load_email_settings(db, settings, *, require_enabled: bool = True) -> EmailRuntimeConfig | None:
    row = db.get(EmailNotificationSettings, 1)
    if row is None or (require_enabled and not row.enabled):
        return None
    password: str | None = None
    if row.smtp_password_enc:
        try:
            password = decrypt_smtp_password(settings.auth_secret.get_secret_value(), row.smtp_password_enc)
        except Exception:
            logger.warning('email_settings_password_decrypt_failed')
            return None
    try:
        validated = validate_email_config(
            enabled=row.enabled,
            recipient_email=row.recipient_email,
            smtp_host=row.smtp_host,
            smtp_port=int(row.smtp_port),
            smtp_security=row.smtp_security,
            smtp_username=row.smtp_username,
            smtp_password=password,
            from_email=row.from_email,
            from_name=row.from_name,
            require_complete=True,
        )
    except EmailConfigError:
        return None
    return EmailRuntimeConfig(
        enabled=bool(row.enabled),
        recipients=validated['recipients'],
        smtp_host=validated['smtp_host'],
        smtp_port=validated['smtp_port'],
        smtp_security=validated['smtp_security'],
        smtp_username=validated['smtp_username'],
        smtp_password=password,
        from_email=validated['effective_from'],
        from_name=validated['from_name'] or 'SXBet Sports',
    )


def record_order_email_sent(
    db,
    *,
    entity_type: str,
    entity_id: uuid.UUID | str,
    recipients: list[str],
    actor_id=None,
    trigger: str = 'auto',
) -> None:
    eid = entity_id if isinstance(entity_id, uuid.UUID) else uuid.UUID(str(entity_id))
    db.add(
        AuditEvent(
            actor_id=actor_id,
            action='order_email_sent',
            entity_type=entity_type,
            entity_id=eid,
            details={
                'recipient_email': ', '.join(recipients),
                'trigger': trigger,
            },
        )
    )


def sent_email_entity_ids(db, entity_type: str, entity_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not entity_ids:
        return set()
    rows = db.scalars(
        select(AuditEvent.entity_id)
        .where(
            AuditEvent.action == 'order_email_sent',
            AuditEvent.entity_type == entity_type,
            AuditEvent.entity_id.in_(entity_ids),
        )
        .distinct()
    )
    return {row for row in rows if row is not None}


def _format_utc8(value: object, empty: str = '暂无记录') -> str:
    if not value:
        return empty
    try:
        dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TZ_UTC8)
    else:
        dt = dt.astimezone(_TZ_UTC8)
    return dt.strftime('%Y-%m-%d %H:%M:%S UTC+8')


def _decimal_str(value: object) -> Decimal | None:
    if value is None or value == '':
        return None
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def _trim_decimal(value: Decimal) -> str:
    text = format(value, 'f')
    if '.' in text:
        text = text.rstrip('0').rstrip('.')
    return text or '0'


def _html_card(*, badge: str, title: str, rows: list[tuple[str, str]], legs: list[str] | None = None, footer: str) -> str:
    row_html = ''.join(
        '<tr>'
        f'<td style="padding:6px 12px 6px 0;color:#526b60;font-size:13px;white-space:nowrap;vertical-align:top;">{html.escape(label)}</td>'
        f'<td style="padding:6px 0;color:#18332b;font-size:13px;font-weight:600;">{html.escape(val)}</td>'
        '</tr>'
        for label, val in rows
    )
    legs_html = ''
    if legs:
        items = ''.join(
            f'<li style="margin:6px 0;padding:8px 10px;background:#f4f8f5;border:1px solid #dce8e0;border-radius:8px;color:#1b382f;font-size:13px;">{html.escape(leg)}</li>'
            for leg in legs
        )
        legs_html = (
            '<div style="margin-top:14px;">'
            '<div style="font-size:12px;font-weight:700;color:#486459;margin-bottom:6px;">串关明细</div>'
            f'<ul style="list-style:none;margin:0;padding:0;">{items}</ul>'
            '</div>'
        )
    return (
        '<!doctype html><html><body style="margin:0;padding:20px;background:#eef4f0;font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',\'PingFang SC\',\'Microsoft YaHei\',sans-serif;">'
        '<div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #d5e3da;border-radius:14px;overflow:hidden;">'
        '<div style="padding:18px 22px;background:linear-gradient(120deg,#183c36,#2a5950);color:#f5faf7;">'
        f'<div style="font-size:11px;letter-spacing:.08em;opacity:.85;text-transform:uppercase;">{html.escape(badge)}</div>'
        f'<h2 style="margin:6px 0 0;font-size:18px;font-weight:700;">{html.escape(title)}</h2>'
        '</div>'
        '<div style="padding:18px 22px;">'
        f'<table style="width:100%;border-collapse:collapse;">{row_html}</table>'
        f'{legs_html}'
        f'<div style="margin-top:16px;padding-top:12px;border-top:1px solid #e6efe9;font-size:12px;color:#6b8075;">{html.escape(footer)}</div>'
        '</div></div></body></html>'
    )


def render_single_order_email(order: dict) -> tuple[str, str]:
    mode_label = 'Maker 挂单' if order.get('order_mode') == 'maker' else 'Taker 吃单'
    state_label = _SINGLE_STATE_LABELS.get(str(order.get('state') or ''), str(order.get('state') or '状态未知'))
    title = f'{mode_label} · {state_label}'

    if order.get('game_id'):
        matchup = f"{order.get('home') or '未知主队'} 对 {order.get('away') or '未知客队'}"
    else:
        matchup = '未关联赛事'
    question = str(order.get('market_question') or '未知盘口')
    outcome_label = str(order.get('outcome_label') or '未知选项')
    symbol = str(order.get('base_token_symbol') or 'USDC')
    market_line = f'{matchup} · {question} · {outcome_label}'

    stake = order.get('stake_amount') or order.get('size')
    filled_stake = order.get('filled_stake')
    odds = order.get('decimal_odds')
    payout = order.get('expected_payout')
    summary_parts = [f'投注 {stake} {symbol}']
    if odds:
        summary_parts.append(f'赔率 {odds}')
    if payout:
        summary_parts.append(f'预计返还 {payout} {symbol}')
    if filled_stake is not None and str(filled_stake) != str(stake):
        summary_parts.append(f'已成交 {filled_stake} {symbol}')
    summary_line = ' · '.join(summary_parts)

    order_ref = str(order.get('external_order_id') or order.get('id') or '-')
    rows = [
        ('赛事与选项', market_line),
        ('金额与赔率', summary_line),
        ('下单时间', _format_utc8(order.get('created_at'))),
        ('比赛开始', _format_utc8(order.get('starts_at'))),
        ('赛果轮询', _format_utc8(order.get('first_poll_at'), '未排期')),
        ('订单编号', order_ref),
    ]
    text_lines = [
        ORDER_EMAIL_SUBJECT,
        '',
        f'【单场交易卡片】{title}',
        *(f'{label}：{val}' for label, val in rows),
        '',
        '来自 SXBet Sports 工作台下单通知',
    ]
    html_body = _html_card(
        badge='SXBET SPORTS · 单场交易卡片',
        title=title,
        rows=rows,
        footer='来自 SXBet Sports 工作台下单通知（以交易记录与 SX Bet 最终对账为准）',
    )
    return '\n'.join(text_lines), html_body


def render_parlay_order_email(parlay: dict) -> tuple[str, str]:
    state_label = _PARLAY_STATE_LABELS.get(str(parlay.get('state') or ''), str(parlay.get('state') or '状态未知'))
    title = f'串关投注 · {state_label}'
    symbol = str(parlay.get('base_token_symbol') or 'USDC')
    parts = [f"本金 {parlay.get('stake_amount') or '-'} {symbol}"]
    if parlay.get('quoted_decimal_odds'):
        parts.append(f"综合赔率 {parlay['quoted_decimal_odds']}")
    if parlay.get('expected_payout'):
        parts.append(f"预计返还 {parlay['expected_payout']} {symbol}")
    amount_line = ' · '.join(parts)

    leg_lines: list[str] = []
    for idx, leg in enumerate(parlay.get('legs') or [], 1):
        matchup = f"{leg.get('home') or '未知主队'} 对 {leg.get('away') or '未知客队'}"
        question = str(leg.get('market_question') or '未知盘口')
        outcome_label = str(leg.get('outcome_label') or '未知选项')
        item_parts = [f'{idx}. {matchup} · {question} · {outcome_label}']
        if leg.get('starts_at'):
            item_parts.append(f"开赛 {_format_utc8(leg['starts_at'])}")
        leg_lines.append(' · '.join(item_parts))

    ref = str(parlay.get('parlay_market_hash') or parlay.get('id') or '-')
    rows = [
        ('本金与赔率', amount_line),
        ('串关腿数', f"{parlay.get('leg_count') or len(leg_lines)} 腿"),
        ('下单时间', _format_utc8(parlay.get('created_at'))),
        ('串关编号', ref),
    ]
    text_lines = [
        ORDER_EMAIL_SUBJECT,
        '',
        f'【串关交易卡片】{title}',
        *(f'{label}：{val}' for label, val in rows),
    ]
    if leg_lines:
        text_lines.append('串关明细：')
        text_lines.extend(leg_lines)
    text_lines.extend(['', '来自 SXBet Sports 工作台下单通知'])

    html_body = _html_card(
        badge='SXBET SPORTS · 串关交易卡片',
        title=title,
        rows=rows,
        legs=leg_lines,
        footer='来自 SXBet Sports 工作台下单通知（以交易记录与 SX Bet 最终对账为准）',
    )
    return '\n'.join(text_lines), html_body


def render_test_email() -> tuple[str, str]:
    sample_order = {
        'id': '00000000-0000-0000-0000-000000000000',
        'order_mode': 'taker',
        'state': 'filled',
        'game_id': 'sample',
        'home': '测试主队',
        'away': '测试客队',
        'market_question': 'Moneyline',
        'outcome_label': '测试主队',
        'stake_amount': '10',
        'decimal_odds': '1.9231',
        'expected_payout': '19.231',
        'base_token_symbol': 'USDC',
        'created_at': datetime.now(_TZ_UTC8).isoformat(),
        'starts_at': datetime.now(_TZ_UTC8).isoformat(),
        'first_poll_at': None,
        'external_order_id': 'TEST-EMAIL-CARD',
    }
    text_body, html_body = render_single_order_email(sample_order)
    note = '这是一封来自 SXBet Sports「工作台 / 系统管理」的测试邮件，用于验证发信服务与收件地址是否可用。'
    text_body = note + '\n\n' + text_body
    html_body = html_body.replace(
        '<div style="padding:18px 22px;">',
        f'<div style="padding:18px 22px;"><p style="margin:0 0 12px;padding:8px 10px;background:#eef7f2;border-radius:8px;color:#1d5c46;font-size:12.5px;">{html.escape(note)}</p>',
        1,
    )
    return text_body, html_body


def send_email(config: EmailRuntimeConfig, *, subject: str, text_body: str, html_body: str) -> None:
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = formataddr((config.from_name or 'SXBet Sports', config.from_email))
    msg['To'] = ', '.join(config.recipients)
    msg.set_content(text_body, subtype='plain', charset='utf-8')
    msg.add_alternative(html_body, subtype='html', charset='utf-8')

    if config.smtp_security == 'ssl':
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS, context=context) as smtp:
            if config.smtp_username and config.smtp_password:
                smtp.login(config.smtp_username, config.smtp_password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS) as smtp:
            if config.smtp_security == 'starttls':
                smtp.starttls(context=ssl.create_default_context())
            if config.smtp_username and config.smtp_password:
                smtp.login(config.smtp_username, config.smtp_password)
            smtp.send_message(msg)


def _dispatch_email_thread(
    engine,
    config: EmailRuntimeConfig,
    *,
    kind: str,
    entity_type: str,
    target_id: object,
    text_body: str,
    html_body: str,
) -> None:
    def _worker() -> None:
        try:
            send_email(config, subject=ORDER_EMAIL_SUBJECT, text_body=text_body, html_body=html_body)
            logger.info('order_email_notification_sent kind=%s id=%s', kind, target_id)
        except Exception as exc:
            logger.warning('order_email_notification_failed kind=%s id=%s error=%s', kind, target_id, type(exc).__name__)
            return
        if target_id:
            try:
                from sqlalchemy.orm import Session

                with Session(engine) as db, db.begin():
                    record_order_email_sent(
                        db,
                        entity_type=entity_type,
                        entity_id=str(target_id),
                        recipients=config.recipients,
                        trigger='auto',
                    )
            except Exception as exc:
                logger.warning(
                    'order_email_audit_record_failed kind=%s id=%s error=%s', kind, target_id, type(exc).__name__
                )

    thread = threading.Thread(target=_worker, name=f'sxbet-email-{kind}', daemon=True)
    thread.start()


def _load_runtime_config_safely(engine, settings) -> EmailRuntimeConfig | None:
    from sqlalchemy.orm import Session

    try:
        with Session(engine) as db:
            return load_email_settings(db, settings)
    except Exception as exc:
        logger.warning('order_email_settings_load_failed error=%s', type(exc).__name__)
        return None


def notify_single_order_async(engine, settings, order_data: dict) -> bool:
    config = _load_runtime_config_safely(engine, settings)
    if config is None:
        return False
    text_body, html_body = render_single_order_email(order_data)
    _dispatch_email_thread(
        engine,
        config,
        kind='single',
        entity_type='trade_intent',
        target_id=order_data.get('id'),
        text_body=text_body,
        html_body=html_body,
    )
    return True


def notify_parlay_order_async(engine, settings, parlay_data: dict) -> bool:
    config = _load_runtime_config_safely(engine, settings)
    if config is None:
        return False
    text_body, html_body = render_parlay_order_email(parlay_data)
    _dispatch_email_thread(
        engine,
        config,
        kind='parlay',
        entity_type='parlay_request',
        target_id=parlay_data.get('id'),
        text_body=text_body,
        html_body=html_body,
    )
    return True
