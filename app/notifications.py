"""Optional outbound email and Telegram digest. Never requires paid services.

dispatch() sends pending alerts and marks them as notified only when a channel accepted them.
send_test() sends one fixed message through the same channels and never touches alerts.
"""

import logging
import smtplib
from email.message import EmailMessage

import requests

from . import config, database
from . import repository as repo

LOG = logging.getLogger('radar.notifications')


def _email(subject, body):
    mail = config.smtp()
    host, sender, to = mail['host'], mail['sender'], mail['to']
    if not (host and sender and to):
        return False
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = sender
    msg['To'] = to
    msg.set_content(body)
    port = mail['port']
    with smtplib.SMTP_SSL(host, port, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20) as smtp:
        if port != 465 and mail['starttls']:
            smtp.starttls()
        if mail['username']:
            smtp.login(mail['username'], mail['password'])
        smtp.send_message(msg)
    return True


def _telegram(text):
    tg = config.telegram()
    token, chat = tg['token'], tg['chat_id']
    if not (token and chat):
        return False
    # Telegram API text limit 4096; transmit chunks preserving boundaries.
    for i in range(0, len(text), 3800):
        try:
            resp = requests.post(
                'https://api.telegram.org/bot' + token + '/sendMessage',
                json={'chat_id': chat, 'text': text[i : i + 3800], 'disable_web_page_preview': True},
                timeout=20,
            )
            resp.raise_for_status()
        except requests.RequestException as err:
            status = getattr(getattr(err, 'response', None), 'status_code', None)
            detail = (
                f'Telegram recusou ({status})'
                if status
                else f'falha de rede ao falar com o Telegram ({type(err).__name__})'
            )
            raise RuntimeError(detail) from None
    return True


def _deliver(title, lines, subject, *, tolerant=False):
    """Send through every configured channel. Returns the channels that accepted the message."""
    sent_to = []
    extra = [f'Lista completa: {config.public_url()}'] if config.public_url() else []
    full_lines = [*lines, *extra]
    body = f'{title}\n\n' + '\n\n'.join(full_lines)
    channels = (
        ('email', lambda: _email(subject, body)),
        ('telegram', lambda: _telegram(f'🔔 {title}\n\n' + '\n\n'.join(full_lines))),
    )
    for name, send in channels:
        if not tolerant:
            if send():
                sent_to.append(name)
            continue
        try:
            if send():
                sent_to.append(name)
        except Exception as err:
            LOG.warning('Falha ao enviar aviso via %s: %s', name, err)
    return sent_to


def _obsolete(alert):
    item = repo.fetch_one(alert['opportunity_id']) if alert.get('opportunity_id') else None
    return bool(item and (item.get('dismissed') or item.get('status') == 'closed'))


def dispatch():
    with database.connection() as db:
        pending = [
            dict(r)
            for r in db.execute("SELECT * FROM alerts WHERE notified=0 AND kind <> 'coverage' ORDER BY id LIMIT 100")
        ]
    stale = [a for a in pending if _obsolete(a)]
    if stale:
        # Found and then discarded (old contest, ranking list, closed registration): not worth a message.
        with database.DB_LOCK, database.connection() as db:
            db.executemany('UPDATE alerts SET notified=1 WHERE id=?', [(a['id'],) for a in stale])
            db.commit()
        pending = [a for a in pending if a not in stale]
    if not pending:
        return {'sent': 0, 'reason': 'no pending events'}
    lines = [f'• {a["text"]}' for a in pending]
    sent_to = _deliver(
        f'{config.app_name()} — alertas pendentes',
        lines,
        f'[{config.app_name()}] {len(pending)} aviso(s) de concurso',
        tolerant=True,
    )
    if sent_to:
        with database.DB_LOCK, database.connection() as db:
            db.executemany('UPDATE alerts SET notified=1 WHERE id=?', [(a['id'],) for a in pending])
            db.commit()
    return {'sent': len(pending) if sent_to else 0, 'channels': sent_to}


def send_test():
    """One fixed message through the configured channels. Does not change any alert."""
    sent_to = _deliver(
        f'{config.app_name()} — teste de aviso',
        ['Se você recebeu esta mensagem, o canal de avisos está funcionando.'],
        f'[{config.app_name()}] teste de aviso',
    )
    return {'channels': sent_to, 'configured': config.notifications_configured()}
