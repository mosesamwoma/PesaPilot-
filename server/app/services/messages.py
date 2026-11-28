import re
from uuid import UUID

from app.config import InternalSettings
from app.db import Database, audit
from app.security import Crypto
from app.services import commands
from app.mpesa.parser import sanitize_text

ID_VALUE_RE = re.compile(r"^\d{5,20}$")
JID_RE = re.compile(r"^\d{5,20}(?::\d{1,3})?@(?:s\.whatsapp\.net|lid)$")
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{3,120}$")

CLOSED_TEXT = "PesaPilot- isn't accepting new members right now. Please try again later."

CONSENT_TEXT = (
    "👋 Welcome to *PesaPilot-*, a private M-Pesa spending assistant.\n\n"
    "*What we store:* the transaction details parsed from the M-Pesa SMS you upload (amounts, dates, balances, "
    "the names and masked numbers of who you paid), your budgets, and your WhatsApp number. "
    "The raw SMS text is used only to read those details and is discarded as soon as your upload is processed.\n"
    "*Why:* only to answer your questions and send the messages you opt into.\n"
    "*AI:* if enabled, the *text of your question* (never your transactions) may be sent to Groq to understand it.\n"
    "*Your control:* send *delete my data* at any time to erase everything.\n"
    "*Contact:* {contact}\n\n"
    "Reply *AGREE* to accept and continue."
)

WELCOME_TEXT = (
    "✅ You're in. Next step: send *upload* to get a private link for importing your M-Pesa SMS history.\n"
    "Send *help* any time to see what I can do."
)


class InboundError(ValueError):
    pass


def validate_identities(raw_ids: list[dict]) -> list[tuple]:
    seen = []
    for item in raw_ids:
        kind = item.get("kind")
        value = item.get("value")
        if kind not in ("pn", "lid") or not isinstance(value, str) or not ID_VALUE_RE.fullmatch(value):
            raise InboundError("invalid identity")
        if (kind, value) not in seen:
            seen.append((kind, value))
    if not 1 <= len(seen) <= 4:
        raise InboundError("invalid identity count")
    return seen


def process_inbound(db: Database, crypto: Crypto, settings: InternalSettings, ids: list[dict],
                    reply_jid: str, message_id: str, text: str, llm_client=None, route_fn=None) -> list[str]:
    if not JID_RE.fullmatch(reply_jid or ""):
        raise InboundError("invalid jid")
    if not MESSAGE_ID_RE.fullmatch(message_id or ""):
        raise InboundError("invalid message id")
    identities = validate_identities(ids)
    clean_text = sanitize_text(text or "").strip()[:500]

    dedupe_key = crypto.identity_hash("msg", f"{identities[0][0]}:{identities[0][1]}:{message_id}").hex()
    with db.tx() as conn:
        fresh = conn.execute(
            "INSERT INTO inbound_dedupe (message_id) VALUES (%s) ON CONFLICT DO NOTHING RETURNING message_id",
            (dedupe_key,),
        ).fetchone()
    if not fresh:
        return []

    hashes = [crypto.identity_hash(kind, value) for kind, value in identities]
    with db.tx() as conn:
        row = conn.execute(
            "SELECT * FROM identify_user(%s, %s, %s, %s)",
            (hashes, crypto.encrypt(reply_jid), settings.signups_open, settings.limits.max_users),
        ).fetchone()
        if row["closed"]:
            return [CLOSED_TEXT]
        user_id: UUID = row["user_id"]
        if row["created"]:
            audit(conn, "user_created", user_id)

    if row["status"] == "pending_consent":
        if re.fullmatch(r"delete (?:my )?(?:data|account)|erase my data", clean_text.lower().strip(" .!")):
            with db.tx(user_id) as conn:
                audit(conn, "user_deleted", user_id)
                conn.execute("SELECT delete_current_user()")
            return ["🗑️ Your details have been erased."]
        if clean_text.strip().lower().strip(" .!") in ("agree", "i agree", "yes i agree"):
            with db.tx(user_id) as conn:
                conn.execute(
                    "UPDATE users SET status = 'active', consent_version = %s, consent_at = now() "
                    "WHERE id = %s AND status = 'pending_consent'",
                    (settings.consent_version, str(user_id)),
                )
                audit(conn, "consent_given", user_id, version=settings.consent_version)
            return [WELCOME_TEXT]
        return [CONSENT_TEXT.format(contact=settings.support_contact)]

    ctx = commands.Context(db=db, settings=settings, user_id=user_id, llm_client=llm_client)
    if route_fn is not None:
        ctx.route_fn = route_fn
    return commands.handle_active(ctx, clean_text)

