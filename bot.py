import os
import sqlite3
import logging
from datetime import datetime, timedelta, timezone

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, ContextTypes
)

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
CHANNEL = os.environ.get("CHANNEL", "@HE6TMM")
DB_PATH = os.environ.get("DB_PATH", "accounts.db")
COOLDOWN_HOURS = 24

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO
)
# Avoid accidentally logging account credentials.
logging.getLogger("httpx").setLevel(logging.WARNING)

def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS inventory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                password TEXT NOT NULL,
                added_at TEXT NOT NULL,
                delivered_to INTEGER,
                delivered_at TEXT
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS claims (
                user_id INTEGER PRIMARY KEY,
                last_claim TEXT NOT NULL
            )
        """)

def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)

async def subscribed(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    try:
        member = await context.bot.get_chat_member(CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False

def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 الاشتراك بالقناة", url="https://t.me/HE6TMM")],
        [InlineKeyboardButton("✅ تحقق واستلم حساب", callback_data="claim")],
        [InlineKeyboardButton("⏳ موعد الاستلام القادم", callback_data="status")]
    ])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🚘 أهلاً بيك في بوت توزيع حسابات كار\\n"
        "اشترك بالقناة أولاً، وبعدها اضغط تحقق واستلم حساب.\\n"
        "يسمح بحساب واحد كل 24 ساعة.",
        reply_markup=main_keyboard()
    )

async def claim_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id

    if not await subscribed(uid, context):
        await q.message.reply_text(
            "❌ لازم تشترك بالقناة أولاً: https://t.me/HE6TMM\\n"
            "بعد الاشتراك اضغط تحقق واستلم حساب.",
            reply_markup=main_keyboard()
        )
        return

    now = datetime.now(timezone.utc)
    now_s = now.isoformat()

    # Lock transaction so two simultaneous clicks cannot receive same account.
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT last_claim FROM claims WHERE user_id = ?", (uid,)
        ).fetchone()

        if row:
            last = datetime.fromisoformat(row["last_claim"])
            next_time = last + timedelta(hours=COOLDOWN_HOURS)
            if now < next_time:
                remaining = next_time - now
                hours = int(remaining.total_seconds() // 3600)
                minutes = int((remaining.total_seconds() % 3600) // 60)
                db.rollback()
                await q.message.reply_text(
                    f"⏳ استلمت حسابك مسبقاً. ارجع بعد {hours} ساعة و{minutes} دقيقة."
                )
                return

        account = db.execute(
            "SELECT id, email, password FROM inventory "
            "WHERE delivered_to IS NULL ORDER BY id LIMIT 1"
        ).fetchone()

        if not account:
            db.rollback()
            await q.message.reply_text("📦 خلصت الحسابات حالياً. انتظر الدفعة الجديدة.")
            return

        db.execute(
            "UPDATE inventory SET delivered_to = ?, delivered_at = ? WHERE id = ?",
            (uid, now_s, account["id"])
        )
        db.execute("""
            INSERT INTO claims(user_id, last_claim) VALUES(?, ?)
            ON CONFLICT(user_id) DO UPDATE SET last_claim = excluded.last_claim
        """, (uid, now_s))
        db.commit()

        await q.message.reply_text(
            "🎁 هذا حسابك اليومي:\\n\\n"
            f"📧 الإيميل: `{account['email']}`\\n"
            f"🔑 كلمة المرور: `{account['password']}`\\n\\n"
            "احتفظ بالمعلومات ولا تشاركها مع الآخرين.",
            parse_mode="Markdown"
        )
    except Exception:
        db.rollback()
        logging.exception("Claim failed")
        await q.message.reply_text("صار خطأ أثناء الاستلام. حاول مرة ثانية.")
    finally:
        db.close()

async def status_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    with connect() as db:
        row = db.execute("SELECT last_claim FROM claims WHERE user_id = ?", (uid,)).fetchone()
    if not row:
        await q.message.reply_text("🎁 تگدر تستلم حسابك الآن إذا كنت مشترك بالقناة.")
        return
    next_time = datetime.fromisoformat(row["last_claim"]) + timedelta(hours=COOLDOWN_HOURS)
    now = datetime.now(timezone.utc)
    if now >= next_time:
        await q.message.reply_text("✅ صار بإمكانك استلام حساب جديد.")
    else:
        remaining = next_time - now
        hours = int(remaining.total_seconds() // 3600)
        minutes = int((remaining.total_seconds() % 3600) // 60)
        await q.message.reply_text(f"⏳ باقي {hours} ساعة و{minutes} دقيقة.")

async def addaccount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    raw = update.message.text.partition("\n")[2].strip()
    if not raw:
        await update.message.reply_text(
            "أرسل الحسابات بهذا الشكل بعد الأمر /addaccount:\\n"
            "email1@example.com | password1\\n"
            "email2@example.com | password2"
        )
        return

    rows = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if "|" not in line:
            await update.message.reply_text(
                f"❌ صيغة غير صحيحة بهذا السطر:\\n{line}\\n"
                "استخدم: email | password"
            )
            return
        email, password = [part.strip() for part in line.split("|", 1)]
        if not email or not password:
            await update.message.reply_text("❌ الإيميل وكلمة المرور ما يصير يكونن فارغات.")
            return
        rows.append((email, password, datetime.now(timezone.utc).isoformat()))

    with connect() as db:
        db.executemany(
            "INSERT INTO inventory(email, password, added_at) VALUES(?, ?, ?)", rows
        )
    await update.message.reply_text(f"✅ تمت إضافة {len(rows)} حساب إلى المخزون.")

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    with connect() as db:
        available = db.execute(
            "SELECT COUNT(*) n FROM inventory WHERE delivered_to IS NULL"
        ).fetchone()["n"]
        sent = db.execute(
            "SELECT COUNT(*) n FROM inventory WHERE delivered_to IS NOT NULL"
        ).fetchone()["n"]
        users = db.execute("SELECT COUNT(*) n FROM claims").fetchone()["n"]
    await update.message.reply_text(
        f"📦 المتوفر: {available}\\n🎁 الموزع: {sent}\\n👥 المستلمون: {users}"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_admin(update):
        await update.message.reply_text(
            "أوامر الإدارة:\\n"
            "/addaccount ثم أرسل كل حساب بسطر: email | password\\n"
            "/stats لعرض المخزون والتوزيع"
        )
    else:
        await update.message.reply_text("استخدم /start لفتح قائمة البوت.")

def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addaccount", addaccount))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(claim_callback, pattern="^claim$"))
    app.add_handler(CallbackQueryHandler(status_callback, pattern="^status$"))
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
