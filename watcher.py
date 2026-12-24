import os
import asyncio
import json
import time
import re  # مكتبة الريجكس لاستخراج الأرقام الصافية وتجاوز الإيموجيات
import urllib.request
import urllib.error
import urllib.parse
import subprocess  # لتنفيذ أوامر git المباشرة داخل GitHub Actions
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import RPCError

# توقيع خاص لتمييز الرسائل المرسلة من السكربت وتجاهل أي أوامر بداخلها
SCRIPT_SIGNATURE = "🤖 [YT-SCRIPT]"

# --- دالة مساعدة لتحويل المعرفات ---
def parse_entity(val):
    if not val:
        return None
    val_str = str(val).strip()
    if val_str.isdigit() or (val_str.startswith('-') and val_str[1:].isdigit()):
        return int(val_str)
    return val_str

def extract_channel_id_from_line(channel_line):
    """استخراج معرّف القناة من سطر في channels.txt أو archive_queue.txt بنفس المنطق الأصلي"""
    channel_id_match = re.search(r'channel_id=([A-Za-z0-9_-]+)', channel_line)
    if channel_id_match:
        return channel_id_match.group(1)
    channel_id_direct = re.search(r'channel/(UC[A-Za-z0-9_-]+)', channel_line)
    if channel_id_direct:
        return channel_id_direct.group(1)
    return channel_line.strip()

def format_channel_link(channel_line, channel_id):
    """تنسيق القناة كرابط يوتيوب قابل للفتح مباشرة"""
    if channel_id and channel_id.startswith('UC'):
        return f"https://www.youtube.com/channel/{channel_id}"
    if channel_line.startswith(('http://', 'https://')):
        return channel_line
    return f"<code>{channel_line}</code>"

def format_new_channel_line(channel_id, existing_lines):
    """تنسيق القناة الجديدة تلقائياً بنفس صيغة باقي الروابط الموجودة في channels.txt"""
    for line in existing_lines:
        clean = line.strip()
        if not clean:
            continue
        m_param = re.match(r'^(.*channel_id=)(UC[A-Za-z0-9_-]+)(.*)$', clean)
        if m_param:
            return f"{m_param.group(1)}{channel_id}{m_param.group(3)}"
        m_path = re.match(r'^(.*channel/)(UC[A-Za-z0-9_-]+)(.*)$', clean)
        if m_path:
            return f"{m_path.group(1)}{channel_id}{m_path.group(3)}"
        if re.fullmatch(r'UC[A-Za-z0-9_-]+', clean):
            return channel_id
    return f"https://www.youtube.com/channel/{channel_id}"

def is_report_message(msg):
    """التحقق مما إذا كانت الرسالة أحد تقارير نهاية الدورة المرسلة من السكربت"""
    if not msg or not getattr(msg, 'out', False):
        return False
    text = (getattr(msg, 'raw_text', None) or getattr(msg, 'text', None) or "").strip()
    report_prefixes = (
        "📊 تقرير تفصيلي لإنهاء الدورة",
        "❌ قائمة القنوات التي فشلت",
        "📊 تقرير الحالات الخاصة والروابط الفاشلة",
    )
    return text.startswith(report_prefixes)

def is_script_message(msg):
    """تمييز الرسائل المرسلة من السكربت عبر التوقيع الخاص به لتجاهل أي أوامر بداخلها"""
    if not msg or not getattr(msg, 'out', False):
        return False
    text = (getattr(msg, 'raw_text', None) or getattr(msg, 'text', None) or "").strip()
    if SCRIPT_SIGNATURE in text or is_report_message(msg):
        return True
    return False

def is_unignore_command(text):
    """التحقق مما إذا كانت الرسالة أمر إلغاء تجاهل / حذف من السجل"""
    return text.startswith(("إلغاء التجاهل", "الغاء التجاهل", "إلغاء تجاهل", "الغاء تجاهل", "حذف من السجل"))

def is_add_channel_command(text):
    """التحقق مما إذا كانت الرسالة أمر إضافة قناة"""
    return text.startswith(("إضافة قنوات", "اضافة قنوات", "إضافة قناة", "اضافة قناة", "أضف قنوات", "اضف قنوات", "أضف قناة", "اضف قناة"))

def is_remove_channel_command(text):
    """التحقق مما إذا كانت الرسالة أمر حذف قناة"""
    return text.startswith(("حذف قنوات", "حذف قناة", "إزالة قنوات", "ازالة قنوات", "إزالة قناة", "ازالة قناة", "مسح قنوات", "مسح قناة"))

def is_archive_channel_command(text):
    """التحقق مما إذا كانت الرسالة أمر أرشفة قناة بالكامل بالتقسيط"""
    return text.startswith((
        "أرشفة قنوات", "ارشفة قنوات", "أرشفة قناة", "ارشفة قناة",
        "أرشف قنوات", "ارشف قنوات", "أرشف قناة", "ارشف قناة",
        "أرشفة", "ارشفة"
    ))

def is_cancel_archive_command(text):
    """التحقق مما إذا كانت الرسالة أمر إلغاء/إيقاف أرشفة قناة"""
    return text.startswith((
        "إلغاء أرشفة قنوات", "الغاء ارشفة قنوات", "إلغاء ارشفة قنوات", "الغاء أرشفة قنوات",
        "إلغاء أرشفة قناة", "الغاء ارشفة قناة", "إلغاء ارشفة قناة", "الغاء أرشفة قناة",
        "إلغاء الأرشفة", "الغاء الارشفة", "إلغاء أرشفة", "الغاء ارشفة", "إلغاء ارشفة", "الغاء أرشفة",
        "إيقاف أرشفة", "ايقاف ارشفة", "إيقاف ارشفة", "ايقاف أرشفة",
        "حذف من الأرشفة", "حذف من الارشفة"
    ))

def extract_youtube_ids(text):
    """استخراج معرّفات فيديوهات يوتيوب من الروابط المختلفة أو المعرّفات المباشرة"""
    ids = []
    seen = set()

    # 1. استخراج المعرّف من روابط يوتيوب (watch, youtu.be, shorts, live, embed)
    url_pattern = r'(?:youtube\.com/watch\?(?:[^&\s]*&)*v=|youtu\.be/|youtube\.com/(?:shorts|live|embed)/)([A-Za-z0-9_-]{11})'
    for match in re.findall(url_pattern, text):
        if match not in seen:
            seen.add(match)
            ids.append(match)

    # 2. دعم لصق الـ ID مباشرة (في سطر مستقل أو بعد الأمر مباشرة)
    cmd_prefixes = ("إلغاء التجاهل", "الغاء التجاهل", "إلغاء تجاهل", "الغاء تجاهل", "حذف من السجل", "تجاهل")
    for line in text.splitlines():
        clean_line = line.strip()
        for prefix in cmd_prefixes:
            if clean_line.startswith(prefix):
                clean_line = clean_line[len(prefix):].lstrip(" :-\t")
                break
        if re.fullmatch(r'[A-Za-z0-9_-]{11}', clean_line) and clean_line not in seen:
            seen.add(clean_line)
            ids.append(clean_line)

    return ids

def extract_channel_inputs(text):
    """استخراج روابط القنوات أو اليوزرات (@handle) أو معرّفات UC من رسالة الأمر"""
    cmd_prefixes = (
        "إلغاء أرشفة قنوات", "الغاء ارشفة قنوات", "إلغاء ارشفة قنوات", "الغاء أرشفة قنوات",
        "إلغاء أرشفة قناة", "الغاء ارشفة قناة", "إلغاء ارشفة قناة", "الغاء أرشفة قناة",
        "إلغاء الأرشفة", "الغاء الارشفة", "إلغاء أرشفة", "الغاء ارشفة", "إلغاء ارشفة", "الغاء أرشفة",
        "إيقاف أرشفة", "ايقاف ارشفة", "إيقاف ارشفة", "ايقاف أرشفة",
        "حذف من الأرشفة", "حذف من الارشفة",
        "أرشفة قنوات", "ارشفة قنوات", "أرشفة قناة", "ارشفة قناة",
        "أرشف قنوات", "ارشف قنوات", "أرشف قناة", "ارشف قناة",
        "أرشفة", "ارشفة",
        "إضافة قنوات", "اضافة قنوات", "إضافة قناة", "اضافة قناة",
        "أضف قنوات", "اضف قنوات", "أضف قناة", "اضف قناة",
        "حذف قنوات", "حذف قناة", "إزالة قنوات", "ازالة قنوات",
        "إزالة قناة", "ازالة قناة", "مسح قنوات", "مسح قناة"
    )
    cleaned_lines = []
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        if i == 0:
            for prefix in cmd_prefixes:
                if s.startswith(prefix):
                    s = s[len(prefix):].lstrip(" :-\t")
                    break
        if s:
            cleaned_lines.append(s)

    cleaned_text = "\n".join(cleaned_lines)
    inputs = []
    seen = set()

    for token in re.split(r'\s+', cleaned_text):
        tok = token.strip().strip('<>()[]{}"\'،,')
        if not tok:
            continue
        is_yt_url = ('youtube.com' in tok.lower() or 'youtu.be' in tok.lower())
        is_handle = tok.startswith('@') and len(tok) > 1
        is_uc_id = bool(re.fullmatch(r'UC[A-Za-z0-9_-]{15,}', tok))
        if (is_yt_url or is_handle or is_uc_id) and tok not in seen:
            seen.add(tok)
            inputs.append(tok)

    return inputs

def _resolve_channel_id_sync(raw_input, api_key):
    """تحويل رابط القناة أو اليوزر (@handle / /c/ / /user/) إلى معرّف UC تلقائياً"""
    cleaned = raw_input.strip().rstrip('/')

    # 1. إذا كان الرابط يحتوي مسبقاً على معرّف UC
    m_param = re.search(r'channel_id=(UC[A-Za-z0-9_-]+)', cleaned)
    if m_param:
        return m_param.group(1), ""
    m_path = re.search(r'channel/(UC[A-Za-z0-9_-]+)', cleaned)
    if m_path:
        return m_path.group(1), ""
    if re.fullmatch(r'UC[A-Za-z0-9_-]{15,}', cleaned):
        return cleaned, ""

    # 2. محاولة التحويل عبر YouTube API إذا كان يوزر (@handle)
    handle = None
    if cleaned.startswith('@'):
        handle = cleaned[1:]
    else:
        m_handle = re.search(r'youtube\.com/@([^/?&#\s]+)', cleaned, re.IGNORECASE)
        if m_handle:
            handle = m_handle.group(1)

    if handle and api_key:
        try:
            handle_unquoted = urllib.parse.unquote(handle).lstrip('@')
            encoded_handle = urllib.parse.quote(handle_unquoted, safe='')
            api_url = f"https://www.googleapis.com/youtube/v3/channels?part=id,snippet&forHandle={encoded_handle}&key={api_key}"
            req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0'})
            data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8'))
            items = data.get('items', [])
            if items:
                return items[0].get('id'), items[0].get('snippet', {}).get('title', '')
        except Exception:
            pass

    # 3. محاولة التحويل عبر YouTube API للروابط القديمة (/user/...)
    m_user = re.search(r'youtube\.com/user/([^/?&#\s]+)', cleaned, re.IGNORECASE)
    if m_user and api_key:
        try:
            user_unquoted = urllib.parse.unquote(m_user.group(1))
            encoded_user = urllib.parse.quote(user_unquoted, safe='')
            api_url = f"https://www.googleapis.com/youtube/v3/channels?part=id,snippet&forUsername={encoded_user}&key={api_key}"
            req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0'})
            data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode('utf-8'))
            items = data.get('items', [])
            if items:
                return items[0].get('id'), items[0].get('snippet', {}).get('title', '')
        except Exception:
            pass

    # 4. طريقة احتياطية بجلب صفحة القناة مباشرة (تدعم /c/ واليوزرات حتى عند نفاد حصة API)
    try:
        if cleaned.startswith('@'):
            page_url = f"https://www.youtube.com/{cleaned}"
        elif cleaned.startswith(('http://', 'https://')):
            page_url = cleaned
        else:
            page_url = f"https://{cleaned}"

        parsed = urllib.parse.urlsplit(page_url)
        safe_path = urllib.parse.quote(urllib.parse.unquote(parsed.path), safe='/@%+~:-._')
        safe_query = urllib.parse.quote(urllib.parse.unquote(parsed.query), safe='=&%+~:-._')
        safe_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, safe_path, safe_query, ''))

        req = urllib.request.Request(
            safe_url,
            headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
                'Accept-Language': 'en-US,en;q=0.9',
                'Cookie': 'CONSENT=YES+cb'
            }
        )
        html_text = urllib.request.urlopen(req, timeout=15).read().decode('utf-8', errors='ignore')

        id_patterns = [
            r'<link\s+rel="canonical"\s+href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"',
            r'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
            r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
            r'"browseId"\s*:\s*"(UC[A-Za-z0-9_-]{22})"',
        ]
        found_id = None
        for pat in id_patterns:
            m = re.search(pat, html_text)
            if m:
                found_id = m.group(1)
                break

        if found_id:
            title_match = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html_text)
            title = title_match.group(1) if title_match else ""
            return found_id, title
    except Exception:
        pass

    return None, ""

async def resolve_channel_id_async(raw_input, api_key):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _resolve_channel_id_sync, raw_input, api_key)

# --- جلب البيانات من البيئة ---
api_id = int(os.environ.get('API_ID', 0))
api_hash = os.environ.get('API_HASH', 'hash')
session_string = os.environ.get('TELEGRAM_SESSION', '')
youtube_api_key = os.environ.get('YOUTUBE_API_KEY', '')

target_bot = parse_entity(os.environ.get('TARGET_BOT', ''))
second_account = parse_entity(os.environ.get('SECOND_ACCOUNT', ''))

ARCHIVE_QUEUE_FILE = 'archive_queue.txt'

# ----------------------------------------------------------------------
client = TelegramClient(StringSession(session_string), api_id, api_hash)
git_push_lock = asyncio.Lock()
removed_history_ids = set()  # معرّفات فيديوهات محذوفة يدوياً لضمان عدم عودتها أثناء الدمج مع GitHub
pending_removed_channel_ids = set()  # معرّفات قنوات محذوفة يدوياً بانتظار المزامنة مع GitHub
session_removed_channel_ids = set()  # معرّفات قنوات محذوفة خلال الدورة الحالية لتخطيها فوراً
pending_removed_archive_ids = set()  # معرّفات قنوات أرشفة محذوفة/مكتملة بانتظار المزامنة مع GitHub
session_removed_archive_ids = set()  # معرّفات قنوات أرشفة تم إلغاؤها خلال الدورة الحالية لتخطيها فوراً
script_sent_msg_ids = set()  # معرّفات الرسائل التي أرسلها السكربت نفسه لتفادي التقاطها كأوامر

def get_downloaded_links():
    """جلب الروابط المحملة سلفاً بدون تكرار"""
    if not os.path.exists('history.txt'): return set()
    with open('history.txt', 'r', encoding='utf-8') as f:
        return {line.strip() for line in f if line.strip()}

def clean_and_sort_history():
    """حذف التكرار وفرز الملف أبجدياً ثم كتابته من جديد"""
    downloaded_set = get_downloaded_links()
    sorted_links = sorted(list(downloaded_set))
    with open('history.txt', 'w', encoding='utf-8') as f:
        for link in sorted_links:
            f.write(link + '\n')
    return downloaded_set

def save_to_history(video_id):
    """إضافة فيديو جديد بنهاية الملف مباشرة لتخفيف الضغط على القرص (الفرز يتم عند البداية وعند الرفع)"""
    removed_history_ids.discard(video_id)
    with open('history.txt', 'a', encoding='utf-8') as f:
        f.write(video_id + '\n')

def remove_from_history(video_ids):
    """حذف معرّفات محددة من السجل المحلي history.txt"""
    to_remove = set(video_ids)
    downloaded_set = get_downloaded_links() - to_remove
    sorted_links = sorted(list(downloaded_set))
    with open('history.txt', 'w', encoding='utf-8') as f:
        for link in sorted_links:
            f.write(link + '\n')
    return downloaded_set

def read_channels_file():
    """قراءة سطور channels.txt"""
    if not os.path.exists('channels.txt'): return []
    with open('channels.txt', 'r', encoding='utf-8') as f:
        return [line.strip() for line in f if line.strip()]

def write_channels_file(lines):
    """كتابة سطور channels.txt"""
    with open('channels.txt', 'w', encoding='utf-8') as f:
        for line in lines:
            if line.strip():
                f.write(line.strip() + '\n')

def read_archive_queue_file():
    """قراءة سطور طابور الأرشفة archive_queue.txt"""
    if not os.path.exists(ARCHIVE_QUEUE_FILE): return []
    with open(ARCHIVE_QUEUE_FILE, 'r', encoding='utf-8') as f:
        return [line.strip() for line in f if line.strip()]

def write_archive_queue_file(lines):
    """كتابة سطور طابور الأرشفة archive_queue.txt"""
    with open(ARCHIVE_QUEUE_FILE, 'w', encoding='utf-8') as f:
        for line in lines:
            if line.strip():
                f.write(line.strip() + '\n')

async def send_safe_message(entity, text, parse_mode='html', reply_to=None, add_signature=True):
    """دالة مساعدة لإرسال الرسائل مع إضافة توقيع السكربت تلقائياً لرسائل الإشعارات والتقارير"""
    if not entity:
        print("⚠️ لم يتم تحديد المستلم للإرسال.")
        return False
    final_text = text
    if add_signature and entity != target_bot and SCRIPT_SIGNATURE not in final_text:
        final_text = f"{final_text}\n\n{SCRIPT_SIGNATURE}"
    try:
        sent = await client.send_message(entity, final_text, parse_mode=parse_mode, reply_to=reply_to)
        if sent and getattr(sent, 'id', None):
            script_sent_msg_ids.add(sent.id)
        return True
    except RPCError as e:
        print(f"❌ خطأ تلغرام أثناء الإرسال إلى {entity}: {e}")
    except Exception as e:
        print(f"❌ خطأ غير متوقع أثناء الإرسال إلى {entity}: {e}")
    return False

async def push_history_to_github_async(trigger_label="تعديل السجل", notify_empty=True, notify_entity=None):
    """تنظيف، فرز، ورفع history.txt فورياً إلى GitHub مع إرسال إشعار تلغرام"""
    target_notify = notify_entity if notify_entity is not None else second_account
    async with git_push_lock:
        try:
            # 1. التنظيف والفرز المحلي أولاً
            clean_and_sort_history()

            # 2. إعداد بيانات المستخدم لـ Git
            subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
            subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

            # 3. جلب النسخة البعيدة من GitHub ودمج المحتويين مع استبعاد أي روابط تم حذفها يدوياً
            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            try:
                remote_history = subprocess.check_output(
                    ["git", "show", "origin/main:history.txt"],
                    stderr=subprocess.DEVNULL, text=True
                )
                remote_ids = {line.strip() for line in remote_history.splitlines() if line.strip()}
                local_ids = get_downloaded_links()
                all_ids = sorted(list((remote_ids.union(local_ids)) - removed_history_ids))
                with open('history.txt', 'w', encoding='utf-8') as f:
                    for vid in all_ids:
                        f.write(vid + '\n')
            except Exception:
                pass

            # 4. حفظ التغييرات وعمل Commit
            subprocess.run(["git", "add", "history.txt"], check=True)
            commit_res = subprocess.run(
                ["git", "commit", "-m", "🤖 تحديث فوري ومنظم لسجل الفيديوهات [skip ci]"],
                capture_output=True, text=True
            )

            if "nothing to commit" in commit_res.stdout or "nothing to commit" in commit_res.stderr:
                removed_history_ids.clear()
                print("ℹ️ السجل على GitHub محدث ومفرز سلفاً ولا توجد تغييرات جديدة.")
                if notify_empty:
                    await send_safe_message(target_notify, f"ℹ️ <b>{trigger_label}:</b> لا توجد تغييرات جديدة لرفعها، السجل محدث سلفاً.")
                return True

            # 5. الرفع المباشر إلى GitHub
            push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
            if push_res.returncode == 0:
                removed_history_ids.clear()
                print(f"🚀 [{trigger_label}] تم تنظيف السجل، فرزه أبجدياً، ورفعه بنجاح إلى GitHub!")
                await send_safe_message(target_notify, f"✅ <b>[{trigger_label}]</b> تم تعديل ورفع سجل <code>history.txt</code> بنجاح إلى GitHub!")
                return True
            else:
                # محاولة احتياطية بإجبار الدمج في حال وجود تعارض بسيط
                subprocess.run(["git", "pull", "origin", "main", "--rebase", "-X", "ours"], check=False)
                push_retry = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
                if push_retry.returncode == 0:
                    removed_history_ids.clear()
                    await send_safe_message(target_notify, f"✅ <b>[{trigger_label}]</b> تم تعديل ورفع السجل بنجاح إلى GitHub بعد حل التنسيق!")
                    return True
                else:
                    raise Exception(push_retry.stderr)

        except Exception as e:
            err_msg = f"⚠️ <b>[{trigger_label}] تعذر الرفع الفوري لسجل history.txt إلى GitHub:</b>\n<code>{str(e)}</code>"
            print(err_msg)
            await send_safe_message(target_notify, err_msg)
            return False

async def push_channels_to_github_async(trigger_label="تحديث القنوات", notify_entity=None):
    """دمج ورفع channels.txt فورياً إلى GitHub بعد إضافة أو حذف قناة"""
    target_notify = notify_entity if notify_entity is not None else second_account
    async with git_push_lock:
        try:
            subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
            subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            try:
                remote_channels_raw = subprocess.check_output(
                    ["git", "show", "origin/main:channels.txt"],
                    stderr=subprocess.DEVNULL, text=True
                )
                remote_lines = [line.strip() for line in remote_channels_raw.splitlines() if line.strip()]
                local_lines = read_channels_file()

                merged_lines = []
                seen_ids = set()

                for line in remote_lines:
                    cid = extract_channel_id_from_line(line)
                    if cid in pending_removed_channel_ids or line in pending_removed_channel_ids:
                        continue
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        merged_lines.append(line)

                for line in local_lines:
                    cid = extract_channel_id_from_line(line)
                    if cid in pending_removed_channel_ids or line in pending_removed_channel_ids:
                        continue
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        merged_lines.append(line)

                write_channels_file(merged_lines)
            except Exception:
                pass

            subprocess.run(["git", "add", "channels.txt"], check=True)
            commit_res = subprocess.run(
                ["git", "commit", "-m", "🤖 تحديث قائمة القنوات channels.txt [skip ci]"],
                capture_output=True, text=True
            )

            if "nothing to commit" in commit_res.stdout or "nothing to commit" in commit_res.stderr:
                pending_removed_channel_ids.clear()
                return True

            push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
            if push_res.returncode == 0:
                pending_removed_channel_ids.clear()
                print(f"🚀 [{trigger_label}] تم رفع تحديث channels.txt بنجاح إلى GitHub!")
                return True
            else:
                subprocess.run(["git", "pull", "origin", "main", "--rebase", "-X", "ours"], check=False)
                push_retry = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
                if push_retry.returncode == 0:
                    pending_removed_channel_ids.clear()
                    return True
                else:
                    raise Exception(push_retry.stderr)

        except Exception as e:
            err_msg = f"⚠️ <b>[{trigger_label}] تعذر رفع تحديث channels.txt إلى GitHub:</b>\n<code>{str(e)}</code>"
            print(err_msg)
            await send_safe_message(target_notify, err_msg)
            return False

async def push_archive_queue_to_github_async(trigger_label="تحديث طابور الأرشفة", notify_entity=None):
    """دمج ورفع archive_queue.txt فورياً إلى GitHub بعد إضافة/إلغاء/اكتمال أرشفة قناة"""
    target_notify = notify_entity if notify_entity is not None else second_account
    async with git_push_lock:
        try:
            subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
            subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            local_lines = read_archive_queue_file()
            try:
                remote_raw = subprocess.check_output(
                    ["git", "show", f"origin/main:{ARCHIVE_QUEUE_FILE}"],
                    stderr=subprocess.DEVNULL, text=True
                )
                remote_lines = [line.strip() for line in remote_raw.splitlines() if line.strip()]
            except Exception:
                remote_lines = []

            merged_lines = []
            seen_ids = set()

            for line in remote_lines:
                cid = extract_channel_id_from_line(line)
                if cid in pending_removed_archive_ids or line in pending_removed_archive_ids:
                    continue
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    merged_lines.append(line)

            for line in local_lines:
                cid = extract_channel_id_from_line(line)
                if cid in pending_removed_archive_ids or line in pending_removed_archive_ids:
                    continue
                if cid not in seen_ids:
                    seen_ids.add(cid)
                    merged_lines.append(line)

            write_archive_queue_file(merged_lines)

            subprocess.run(["git", "add", ARCHIVE_QUEUE_FILE], check=True)
            commit_res = subprocess.run(
                ["git", "commit", "-m", f"🤖 تحديث طابور الأرشفة {ARCHIVE_QUEUE_FILE} [skip ci]"],
                capture_output=True, text=True
            )

            if "nothing to commit" in commit_res.stdout or "nothing to commit" in commit_res.stderr:
                pending_removed_archive_ids.clear()
                return True

            push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
            if push_res.returncode == 0:
                pending_removed_archive_ids.clear()
                print(f"🚀 [{trigger_label}] تم رفع تحديث {ARCHIVE_QUEUE_FILE} بنجاح إلى GitHub!")
                return True
            else:
                subprocess.run(["git", "pull", "origin", "main", "--rebase", "-X", "ours"], check=False)
                push_retry = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
                if push_retry.returncode == 0:
                    pending_removed_archive_ids.clear()
                    return True
                else:
                    raise Exception(push_retry.stderr)

        except Exception as e:
            err_msg = f"⚠️ <b>[{trigger_label}] تعذر رفع تحديث {ARCHIVE_QUEUE_FILE} إلى GitHub:</b>\n<code>{str(e)}</code>"
            print(err_msg)
            await send_safe_message(target_notify, err_msg)
            return False

async def main():
    await client.start()

    script_start_time = time.time()
    MAX_RUN_TIME = 18000  # 5 ساعات
    AUTO_PUSH_INTERVAL = 25  # عدد الفيديوهات الجديدة قبل كل رفع تلقائي دوري
    BUTTON_CONFIRM_TIMEOUT = 60  # مهلة تأكيد استجابة البوت بعد ضغط زر الجودة (بالثواني)
    DOWNLOAD_PROBE_INTERVAL = 1200  # التحقق من استمرار التحميل كل 20 دقيقة بإرسال نفس الرابط
    PROBE_RESPONSE_TIMEOUT = 120  # مهلة انتظار رد البوت على رسالة التحقق (بالثواني)
    MAX_PROBE_RESTARTS = 3  # أقصى عدد مرات لإعادة البدء إذا نسي البوت التحميل

    # إعدادات الأرشفة بالتقسيط (تعمل بعد الانتهاء من كل الفيديوهات الجديدة في channels.txt)
    ARCHIVE_BATCH_PER_CHANNEL = 10  # عدد الفيديوهات القديمة التي تُؤرشف من كل قناة في الدورة الواحدة
    ARCHIVE_MAX_TOTAL_PER_RUN = 50  # السقف الإجمالي لفيديوهات الأرشفة القديمة في الدورة الواحدة
    MAX_ARCHIVE_PAGES_PER_CHANNEL = 200  # سقف أمان لعدد الصفحات (حتى 10,000 فيديو للقناة)

    print("🚀 بدء التشغيل بدعم الأحداث الفورية (Events) والأرشفة بالتقسيط والرفع المباشر لـ GitHub...")

    if not youtube_api_key or not target_bot or not second_account:
        print("❌ خطأ حرج: لم يتم العثور على بعض المتغيرات السرية في البيئة!")
        return

    if not os.path.exists('channels.txt'):
        print("❌ خطأ حرج: ملف channels.txt غير موجود!")
        return

    # حلّ كيانات المحادثات مسبقاً لضمان مطابقة الأحداث بدقة (الحساب الأول + الحساب الثاني)
    try:
        target_bot_chat = await client.get_entity(target_bot)
    except Exception:
        target_bot_chat = target_bot

    try:
        second_account_chat = await client.get_entity(second_account)
    except Exception:
        second_account_chat = second_account

    me_chat = await client.get_me()

    command_chats = [second_account_chat]
    second_id = getattr(second_account_chat, 'id', None)
    if me_chat and getattr(me_chat, 'id', None) != second_id:
        command_chats.append(me_chat)

    # تنظيف وتنسيق السجل الحالي عند بدء التشغيل
    downloaded = clean_and_sort_history()
    channels = read_channels_file()

    new_videos_found = 0
    archived_videos_found = 0
    MAX_VIDEOS_PER_RUN = 1000
    push_state = {"videos_since_last_push": 0}

    successful_channels = 0
    failed_channels = 0
    failed_channels_list = []
    completed_archive_channels = []
    archive_queue_dirty = False

    report_items = []
    time_limit_reached = False
    quota_exceeded = False
    quota_stopped_at = ""

    # 🎛️ معالج موحّد لتنفيذ الأوامر (من الحساب الأول في الرسائل المحفوظة أو محادثة الحساب الثاني، ومن الحساب الثاني)
    async def process_command_message(msg_text, msg_id, reply_target, is_startup=False):
        history_changed = False
        channels_changed = False
        archive_changed = False

        if not is_startup and "عدل التاريخ الان" in msg_text:
            print("📩 تم استلام أمر 'عدل التاريخ الان'، جاري الرفع...")
            pushed = await push_history_to_github_async(
                trigger_label="أمر يدوي",
                notify_empty=True,
                notify_entity=reply_target
            )
            if pushed:
                downloaded.update(get_downloaded_links())
                downloaded.difference_update(removed_history_ids)
                push_state["videos_since_last_push"] = 0
            return history_changed, channels_changed, archive_changed

        # 🛑 أمر إلغاء / إيقاف أرشفة قناة
        if is_cancel_archive_command(msg_text):
            raw_inputs = extract_channel_inputs(msg_text)
            if not raw_inputs:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر إلغاء أرشفة:</b> لم يتم العثور على رابط أو يوزر قناة صالح في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            current_archive = read_archive_queue_file()
            removed_items = []
            not_found = []
            unresolved = []

            for raw_item in raw_inputs:
                cid, title = await resolve_channel_id_async(raw_item, youtube_api_key)
                if not cid:
                    if raw_item in current_archive:
                        current_archive = [l for l in current_archive if l != raw_item]
                        pending_removed_archive_ids.add(raw_item)
                        session_removed_archive_ids.add(raw_item)
                        removed_items.append((raw_item, ""))
                    else:
                        unresolved.append(raw_item)
                    continue

                matched_lines = [l for l in current_archive if extract_channel_id_from_line(l) == cid]
                if not matched_lines:
                    not_found.append((cid, title))
                    continue

                current_archive = [l for l in current_archive if extract_channel_id_from_line(l) != cid]
                pending_removed_archive_ids.add(cid)
                session_removed_archive_ids.add(cid)
                removed_items.append((cid, title))

            if removed_items:
                write_archive_queue_file(current_archive)
                archive_changed = True
                print(f"🛑 [إلغاء أرشفة] تمت إزالة {len(removed_items)} قناة من {ARCHIVE_QUEUE_FILE}.")
                if not is_startup:
                    await push_archive_queue_to_github_async(trigger_label="إلغاء أرشفة قناة", notify_entity=reply_target)

            parts = []
            if removed_items:
                rm_txt = "\n".join(
                    f"• {title + ' — ' if title else ''}{('https://www.youtube.com/channel/' + cid) if cid.startswith('UC') else f'<code>{cid}</code>'}"
                    for cid, title in removed_items
                )
                parts.append(f"🛑 <b>تمت إزالة {len(removed_items)} قناة من طابور الأرشفة بنجاح:</b>\n{rm_txt}")
            if not_found:
                nf_txt = "\n".join(f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}" for cid, title in not_found)
                parts.append(f"ℹ️ <b>قنوات غير موجودة أصلاً في طابور الأرشفة:</b>\n{nf_txt}")
            if unresolved:
                un_txt = "\n".join(f"• <code>{u}</code>" for u in unresolved)
                parts.append(f"⚠️ <b>تعذر استخراج معرّف القناة من:</b>\n{un_txt}")

            await send_safe_message(reply_target, "\n\n".join(parts), reply_to=msg_id)
            return history_changed, channels_changed, archive_changed

        # 📦 أمر أرشفة قناة بالكامل بالتقسيط
        if is_archive_channel_command(msg_text):
            raw_inputs = extract_channel_inputs(msg_text)
            if not raw_inputs:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر أرشفة قناة:</b> لم يتم العثور على رابط أو يوزر قناة صالح في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            current_archive = read_archive_queue_file()
            existing_archive_ids = {extract_channel_id_from_line(l) for l in current_archive}

            added_items = []
            already_queued = []
            unresolved = []

            for raw_item in raw_inputs:
                cid, title = await resolve_channel_id_async(raw_item, youtube_api_key)
                if not cid:
                    unresolved.append(raw_item)
                    continue
                if cid in existing_archive_ids:
                    already_queued.append((cid, title))
                    continue

                entry_line = f"https://www.youtube.com/channel/{cid}"
                current_archive.append(entry_line)
                existing_archive_ids.add(cid)
                pending_removed_archive_ids.discard(cid)
                session_removed_archive_ids.discard(cid)
                added_items.append((cid, title))

            if added_items:
                write_archive_queue_file(current_archive)
                archive_changed = True
                print(f"📦 [أرشفة قناة] تمت إضافة {len(added_items)} قناة إلى {ARCHIVE_QUEUE_FILE}.")
                if not is_startup:
                    await push_archive_queue_to_github_async(trigger_label="إضافة لقائمة الأرشفة", notify_entity=reply_target)

            parts = []
            if added_items:
                lines_txt = "\n".join(
                    f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}"
                    for cid, title in added_items
                )
                parts.append(
                    f"📦 <b>تمت إضافة {len(added_items)} قناة إلى طابور الأرشفة بالتقسيط:</b>\n{lines_txt}\n\n"
                    f"⏳ سيتم أرشفة <code>{ARCHIVE_BATCH_PER_CHANNEL}</code> فيديوهات قديمة منها في كل دورة بعد الانتهاء من كل الفيديوهات الجديدة، وتُزال تلقائياً فور اكتمالها."
                )
            if already_queued:
                ex_txt = "\n".join(f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}" for cid, title in already_queued)
                parts.append(f"ℹ️ <b>قنوات موجودة مسبقاً في طابور الأرشفة:</b>\n{ex_txt}")
            if unresolved:
                un_txt = "\n".join(f"• <code>{u}</code>" for u in unresolved)
                parts.append(f"⚠️ <b>تعذر استخراج معرّف القناة من:</b>\n{un_txt}")

            await send_safe_message(reply_target, "\n\n".join(parts), reply_to=msg_id)
            return history_changed, channels_changed, archive_changed

        # ➕ أمر إضافة قناة / قنوات
        if is_add_channel_command(msg_text):
            raw_inputs = extract_channel_inputs(msg_text)
            if not raw_inputs:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر إضافة قناة:</b> لم يتم العثور على رابط أو يوزر قناة صالح في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            current_lines = read_channels_file()
            existing_ids = {extract_channel_id_from_line(l) for l in current_lines}

            added_items = []
            already_exists = []
            unresolved = []

            for raw_item in raw_inputs:
                cid, title = await resolve_channel_id_async(raw_item, youtube_api_key)
                if not cid:
                    unresolved.append(raw_item)
                    continue
                if cid in existing_ids:
                    already_exists.append((cid, title))
                    continue

                formatted_line = format_new_channel_line(cid, current_lines)
                current_lines.append(formatted_line)
                existing_ids.add(cid)
                pending_removed_channel_ids.discard(cid)
                session_removed_channel_ids.discard(cid)
                channels.append(formatted_line)
                added_items.append((cid, title, formatted_line))

            if added_items:
                write_channels_file(current_lines)
                channels_changed = True
                print(f"➕ [إضافة قناة] تمت إضافة {len(added_items)} قناة جديدة إلى channels.txt.")
                if not is_startup:
                    await push_channels_to_github_async(trigger_label="إضافة قناة", notify_entity=reply_target)

            parts = []
            if added_items:
                lines_txt = "\n".join(
                    f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}\n  ↳ الصيغة المحفوظة: <code>{fmt}</code>"
                    for cid, title, fmt in added_items
                )
                parts.append(f"➕ <b>تمت إضافة {len(added_items)} قناة إلى <code>channels.txt</code> بنجاح:</b>\n{lines_txt}")
            if already_exists:
                ex_txt = "\n".join(f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}" for cid, title in already_exists)
                parts.append(f"ℹ️ <b>قنوات موجودة مسبقاً:</b>\n{ex_txt}")
            if unresolved:
                un_txt = "\n".join(f"• <code>{u}</code>" for u in unresolved)
                parts.append(f"⚠️ <b>تعذر استخراج معرّف القناة من:</b>\n{un_txt}")

            await send_safe_message(reply_target, "\n\n".join(parts), reply_to=msg_id)
            return history_changed, channels_changed, archive_changed

        # 🗑️ أمر حذف قناة / قنوات
        if is_remove_channel_command(msg_text):
            raw_inputs = extract_channel_inputs(msg_text)
            if not raw_inputs:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر حذف قناة:</b> لم يتم العثور على رابط أو يوزر قناة صالح في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            current_lines = read_channels_file()
            removed_items = []
            not_found = []
            unresolved = []

            for raw_item in raw_inputs:
                cid, title = await resolve_channel_id_async(raw_item, youtube_api_key)
                if not cid:
                    # محاولة مطابقة نصية مباشرة كخيار أخير
                    if raw_item in current_lines:
                        current_lines = [l for l in current_lines if l != raw_item]
                        pending_removed_channel_ids.add(raw_item)
                        session_removed_channel_ids.add(raw_item)
                        removed_items.append((raw_item, ""))
                    else:
                        unresolved.append(raw_item)
                    continue

                matched_lines = [l for l in current_lines if extract_channel_id_from_line(l) == cid]
                if not matched_lines:
                    not_found.append((cid, title))
                    continue

                current_lines = [l for l in current_lines if extract_channel_id_from_line(l) != cid]
                pending_removed_channel_ids.add(cid)
                session_removed_channel_ids.add(cid)
                removed_items.append((cid, title))

            if removed_items:
                write_channels_file(current_lines)
                channels_changed = True
                print(f"🗑️ [حذف قناة] تم حذف {len(removed_items)} قناة من channels.txt.")
                if not is_startup:
                    await push_channels_to_github_async(trigger_label="حذف قناة", notify_entity=reply_target)

            parts = []
            if removed_items:
                rm_txt = "\n".join(
                    f"• {title + ' — ' if title else ''}{('https://www.youtube.com/channel/' + cid) if cid.startswith('UC') else f'<code>{cid}</code>'}"
                    for cid, title in removed_items
                )
                parts.append(f"🗑️ <b>تم حذف {len(removed_items)} قناة من <code>channels.txt</code> بنجاح:</b>\n{rm_txt}")
            if not_found:
                nf_txt = "\n".join(f"• {title + ' — ' if title else ''}https://www.youtube.com/channel/{cid}" for cid, title in not_found)
                parts.append(f"ℹ️ <b>قنوات غير موجودة أصلاً في <code>channels.txt</code>:</b>\n{nf_txt}")
            if unresolved:
                un_txt = "\n".join(f"• <code>{u}</code>" for u in unresolved)
                parts.append(f"⚠️ <b>تعذر استخراج معرّف القناة من:</b>\n{un_txt}")

            await send_safe_message(reply_target, "\n\n".join(parts), reply_to=msg_id)
            return history_changed, channels_changed, archive_changed

        # ♻️ أمر إلغاء تجاهل فيديو / حذف من السجل
        if is_unignore_command(msg_text):
            extracted = extract_youtube_ids(msg_text)
            if not extracted:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر إلغاء تجاهل:</b> لم يتم العثور على روابط يوتيوب صالحة في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            newly_removed = []
            for vid in extracted:
                if vid in downloaded:
                    downloaded.discard(vid)
                    removed_history_ids.add(vid)
                    newly_removed.append(vid)

            if not newly_removed:
                await send_safe_message(
                    reply_target,
                    "ℹ️ <b>أمر إلغاء تجاهل:</b> الفيديوهات المرسلة غير موجودة أصلاً في السجل.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            remove_from_history(newly_removed)
            history_changed = True
            print(f"♻️ [إلغاء تجاهل] تم حذف {len(newly_removed)} فيديو من السجل.")
            if not is_startup:
                pushed = await push_history_to_github_async(
                    trigger_label="إلغاء تجاهل فوري",
                    notify_empty=False,
                    notify_entity=reply_target
                )
                if pushed:
                    downloaded.update(get_downloaded_links())
                    downloaded.difference_update(removed_history_ids)
                    push_state["videos_since_last_push"] = 0

            ids_preview = "\n".join(f"• <code>{vid}</code>" for vid in newly_removed[:20])
            more_note = f"\n... و <code>{len(newly_removed) - 20}</code> أخرى." if len(newly_removed) > 20 else ""
            await send_safe_message(
                reply_target,
                f"♻️ <b>تم إلغاء التجاهل بنجاح:</b>\n"
                f"تم حذف <code>{len(newly_removed)}</code> فيديو من <code>history.txt</code> وستُحمّل مجدداً:\n{ids_preview}{more_note}",
                reply_to=msg_id
            )
            return history_changed, channels_changed, archive_changed

        # 🚫 أمر تجاهل فيديو / اعتباره ناجحاً
        if msg_text.startswith("تجاهل"):
            extracted = extract_youtube_ids(msg_text)
            if not extracted:
                await send_safe_message(
                    reply_target,
                    "⚠️ <b>أمر تجاهل:</b> لم يتم العثور على روابط يوتيوب صالحة في رسالتك.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            newly_ignored = []
            for vid in extracted:
                if vid not in downloaded:
                    save_to_history(vid)
                    downloaded.add(vid)
                    newly_ignored.append(vid)

            if not newly_ignored:
                await send_safe_message(
                    reply_target,
                    "ℹ️ <b>أمر تجاهل:</b> جميع الفيديوهات المرسلة موجودة مسبقاً في السجل.",
                    reply_to=msg_id
                )
                return history_changed, channels_changed, archive_changed

            history_changed = True
            print(f"🚫 [تجاهل يدوي] تم استبعاد {len(newly_ignored)} فيديو وإضافتها للسجل.")
            if not is_startup:
                pushed = await push_history_to_github_async(
                    trigger_label="تجاهل يدوي فوري",
                    notify_empty=False,
                    notify_entity=reply_target
                )
                if pushed:
                    downloaded.update(get_downloaded_links())
                    downloaded.difference_update(removed_history_ids)
                    push_state["videos_since_last_push"] = 0

            ids_preview = "\n".join(f"• <code>{vid}</code>" for vid in newly_ignored[:20])
            more_note = f"\n... و <code>{len(newly_ignored) - 20}</code> أخرى." if len(newly_ignored) > 20 else ""
            await send_safe_message(
                reply_target,
                f"🚫 <b>تم التجاهل بنجاح:</b>\n"
                f"تمت إضافة <code>{len(newly_ignored)}</code> فيديو إلى <code>history.txt</code> ولن تُعاد مجدداً:\n{ids_preview}{more_note}",
                reply_to=msg_id
            )
            return history_changed, channels_changed, archive_changed

        return history_changed, channels_changed, archive_changed

    # 🔍 فحص الأوامر المرسلة بعد آخر تقرير فقط (في محادثة الحساب الثاني والرسائل المحفوظة للحساب الأول)
    try:
        startup_history_dirty = False
        startup_channels_dirty = False
        startup_archive_dirty = False
        last_report_date = None

        for chat_target in command_chats:
            is_reports_chat = (chat_target is second_account_chat)
            recent_msgs = []
            async for msg in client.iter_messages(chat_target, limit=100):
                if is_reports_chat and is_report_message(msg):
                    last_report_date = msg.date
                    break
                if not is_reports_chat and last_report_date and msg.date and msg.date <= last_report_date:
                    break
                recent_msgs.append(msg)

            handled_ids = {
                m.reply_to_msg_id
                for m in recent_msgs
                if is_script_message(m) and getattr(m, 'reply_to_msg_id', None)
            }
            max_handled_id = max(handled_ids) if handled_ids else 0

            for msg in reversed(recent_msgs):
                if is_script_message(msg):
                    continue
                if msg.id in handled_ids or msg.id <= max_handled_id:
                    continue
                txt = (msg.raw_text or "").strip()
                if not txt:
                    continue
                if (
                    is_cancel_archive_command(txt)
                    or is_archive_channel_command(txt)
                    or is_add_channel_command(txt)
                    or is_remove_channel_command(txt)
                    or is_unignore_command(txt)
                    or txt.startswith("تجاهل")
                ):
                    h_changed, c_changed, a_changed = await process_command_message(txt, msg.id, chat_target, is_startup=True)
                    startup_history_dirty = startup_history_dirty or h_changed
                    startup_channels_dirty = startup_channels_dirty or c_changed
                    startup_archive_dirty = startup_archive_dirty or a_changed

        if startup_history_dirty:
            pushed = await push_history_to_github_async(trigger_label="تحديث يدوي للسجل (عند البدء)", notify_empty=False)
            if pushed:
                downloaded.update(get_downloaded_links())
                downloaded.difference_update(removed_history_ids)
                push_state["videos_since_last_push"] = 0

        if startup_channels_dirty:
            await push_channels_to_github_async(trigger_label="تحديث القنوات (عند البدء)")
            channels = read_channels_file()

        if startup_archive_dirty:
            await push_archive_queue_to_github_async(trigger_label="تحديث طابور الأرشفة (عند البدء)")
    except Exception as startup_cmd_err:
        print(f"⚠️ تنبيه أثناء فحص الأوامر عند البدء: {startup_cmd_err}")

    # 🔘 استقبال الأوامر الفورية من الحساب الأول والثاني معاً (مع تجاهل أي رسالة تحمل توقيع السكربت)
    async def handle_control_command(event):
        if event.message.id in script_sent_msg_ids or is_script_message(event.message):
            return
        msg_text = (event.raw_text or "").strip()
        if not msg_text:
            return
        reply_target = await event.get_chat()
        await process_command_message(msg_text, event.message.id, reply_target, is_startup=False)

    client.add_event_handler(
        handle_control_command,
        events.NewMessage(chats=command_chats)
    )

    # 🔔 استقبال ردود البوت الفورية (الرسائل الجديدة + الرسائل المعدّلة) عبر الأحداث
    active_queue_ref = {"queue": None}

    async def handle_bot_event(event):
        q = active_queue_ref["queue"]
        if q is not None:
            await q.put(event.message)

    client.add_event_handler(
        handle_bot_event,
        events.NewMessage(chats=target_bot_chat, incoming=True)
    )
    client.add_event_handler(
        handle_bot_event,
        events.MessageEdited(chats=target_bot_chat, incoming=True)
    )

    # 🎬 دالة موحّدة لمعالجة وتحميل فيديو واحد (تُستخدم للفيديوهات الجديدة وفيديوهات الأرشفة)
    async def download_single_video(entry, is_archive=False):
        nonlocal new_videos_found, archived_videos_found, time_limit_reached

        v_id = entry['id']
        video_link = entry['link']

        if v_id in downloaded:
            return "already_downloaded"

        label_tag = "📦 [أرشفة]" if is_archive else "🔥 [فيديو جديد]"
        print(f"{label_tag} معالجة: {entry['title']}")

        MAX_ATTEMPTS = 10
        video_done = False
        final_status = "failed"

        for attempt in range(1, MAX_ATTEMPTS + 1):
            if (time.time() - script_start_time) > MAX_RUN_TIME:
                time_limit_reached = True
                return "time_limit"

            # تجهيز طابور الاستقبال قبل الإرسال حتى لا يضيع أي رد سريع من البوت
            bot_queue = asyncio.Queue()
            active_queue_ref["queue"] = bot_queue

            try:
                sent_msg = await client.send_message(target_bot, video_link)
            except Exception as e:
                active_queue_ref["queue"] = None
                print(f"❌ فشل إرسال الرابط للبوت ({target_bot}): {e}")
                report_items.append(f"❌ <b>فشل إرسال الرابط إلى البوت:</b>\n<code>{str(e)}</code>\n🔗 {video_link}")
                return "failed"

            button_clicked = False
            button_confirm_waiting = False
            button_click_time = 0
            button_msg_id = 0
            button_msg_text = ""

            download_started = False
            last_activity_time = 0
            probe_waiting = False
            probe_sent_time = 0
            probe_msg_id = 0
            probe_forgot_count = 0

            is_completed = False
            should_retry = False
            downloaded_quality = "غير معروفة"

            info_waiting = False
            info_start_time = 0
            info_msg_id = 0

            try:
                while True:
                    now_check = time.time()

                    # 🛡️ شبكة الأمان لسقف الـ 5 ساعات (تعمل دائماً في كل حالات الانتظار)
                    active_timeout = MAX_RUN_TIME - (now_check - script_start_time)
                    timeout_reason = "max_run_time"

                    if info_waiting:
                        rem = 300 - (now_check - info_start_time)
                        if rem < active_timeout:
                            active_timeout = rem
                            timeout_reason = "info"

                    if button_confirm_waiting:
                        rem = BUTTON_CONFIRM_TIMEOUT - (now_check - button_click_time)
                        if rem < active_timeout:
                            active_timeout = rem
                            timeout_reason = "button"

                    if download_started and not info_waiting and not button_confirm_waiting:
                        if probe_waiting:
                            rem = PROBE_RESPONSE_TIMEOUT - (now_check - probe_sent_time)
                            if rem < active_timeout:
                                active_timeout = rem
                                timeout_reason = "probe_no_reply"
                        else:
                            rem = DOWNLOAD_PROBE_INTERVAL - (now_check - last_activity_time)
                            if rem < active_timeout:
                                active_timeout = rem
                                timeout_reason = "download_probe"

                    try:
                        if active_timeout <= 0:
                            if timeout_reason != "max_run_time" and not bot_queue.empty():
                                message = bot_queue.get_nowait()
                            else:
                                raise asyncio.TimeoutError
                        else:
                            message = await asyncio.wait_for(bot_queue.get(), timeout=active_timeout)
                    except asyncio.TimeoutError:
                        if timeout_reason == "max_run_time":
                            print("🛡️ تم بلوغ الحد الأقصى لوقت التشغيل (5 ساعات) أثناء الانتظار. إيقاف آمن لحفظ السجل وإرسال التقرير...")
                            time_limit_reached = True
                            is_completed = True
                            video_done = True
                            final_status = "time_limit"
                            break
                        elif timeout_reason == "info":
                            print("⏰ مضت 5 دقائق دون أي استجابة بعد رسالة 'جلب المعلومات'. إرسال /restart وتجاوز الرابط...")
                            await send_safe_message(target_bot, "/restart", add_signature=False)
                            is_completed = True
                            video_done = True
                            report_items.append(f"❌ <b>فشل التحميل (تجاوز 5 دقائق دون استجابة بعد جلب المعلومات):</b>\n📝 {entry['title']}\n🔗 {video_link}")
                            break
                        elif timeout_reason == "button":
                            if attempt < MAX_ATTEMPTS:
                                print(f"⚠️ الأزرار لم تستجب خلال {BUTTON_CONFIRM_TIMEOUT} ثانية (المحاولة {attempt}/{MAX_ATTEMPTS}). جاري إعادة إرسال الرابط للحصول على أزرار جديدة...")
                                should_retry = True
                                is_completed = True
                                break
                            else:
                                is_completed = True
                                video_done = True
                                report_items.append(f"❌ <b>فشل التحميل بعد {MAX_ATTEMPTS} محاولات (الأزرار لا تستجيب بعد الضغط):</b>\n📝 {entry['title']}\n🔗 {video_link}")
                                print(f"❌ فشل نهائي دون حفظ في الأرشيف (الأزرار لا تستجيب): {entry['title']}")
                                break
                        elif timeout_reason == "download_probe":
                            print(f"🔎 مضت {DOWNLOAD_PROBE_INTERVAL // 60} دقيقة دون وصول الفيديو. جاري إرسال نفس الرابط للتحقق من حالة التحميل...")
                            try:
                                probe_msg = await client.send_message(target_bot, video_link)
                                probe_waiting = True
                                probe_sent_time = time.time()
                                probe_msg_id = probe_msg.id
                            except Exception as probe_err:
                                print(f"⚠️ تعذر إرسال رسالة التحقق للبوت: {probe_err}")
                                last_activity_time = time.time()
                            continue
                        elif timeout_reason == "probe_no_reply":
                            if attempt < MAX_ATTEMPTS:
                                print(f"⚠️ لم يرد البوت على رسالة التحقق خلال {PROBE_RESPONSE_TIMEOUT} ثانية (المحاولة {attempt}/{MAX_ATTEMPTS}). إرسال /restart وإعادة المحاولة...")
                                await send_safe_message(target_bot, "/restart", add_signature=False)
                                should_retry = True
                                is_completed = True
                                break
                            else:
                                print(f"❌ لم يرد البوت على رسالة التحقق بعد {MAX_ATTEMPTS} محاولات. إرسال /restart وتجاوز الرابط...")
                                await send_safe_message(target_bot, "/restart", add_signature=False)
                                is_completed = True
                                video_done = True
                                report_items.append(f"❌ <b>فشل التحميل بعد {MAX_ATTEMPTS} محاولات (توقف البوت عن الاستجابة أثناء التحميل):</b>\n📝 {entry['title']}\n🔗 {video_link}")
                                break

                    now = time.time()

                    try:
                        if message.id <= sent_msg.id:
                            continue

                        msg_text = (message.text or getattr(message, 'caption', '') or "").strip()

                        # ✅ تأكيد استجابة البوت بعد ضغط زر الجودة (حذف الأزرار أو تعديل الرسالة أو إرسال رسالة جديدة)
                        if button_confirm_waiting:
                            if message.id > button_msg_id or (message.id == button_msg_id and (not message.buttons or msg_text != button_msg_text)):
                                button_confirm_waiting = False
                                download_started = True
                                last_activity_time = now
                                print("✅ تم تأكيد استجابة البوت لضغط الزر، والانتظار مستمر حتى اكتمال التحميل...")

                        # ⏳ تأكيد البوت أن الفيديو لا يزال قيد التنزيل (رداً على رسالة التحقق)
                        if "جاري تنزيل هذا الفيديو" in msg_text and "يرجى الانتظار" in msg_text:
                            if probe_waiting:
                                probe_waiting = False
                                last_activity_time = now
                                print("⏳ البوت أكد أن الفيديو لا يزال قيد التنزيل، مستمر بالانتظار...")
                            elif download_started:
                                last_activity_time = now
                            continue

                        # 🔄 في حال نسي البوت التحميل السابق وتجاوب مع رسالة التحقق كطلب جديد
                        if probe_waiting and message.id > probe_msg_id:
                            is_fresh_info = "الحصول على معلومات الفيديو، انتظر قليلاً." in msg_text
                            is_fresh_buttons = bool(message.buttons)
                            if is_fresh_info or is_fresh_buttons:
                                probe_forgot_count += 1
                                if probe_forgot_count > MAX_PROBE_RESTARTS:
                                    is_completed = True
                                    video_done = True
                                    report_items.append(f"❌ <b>فشل التحميل (نسي البوت التحميل أكثر من {MAX_PROBE_RESTARTS} مرات متتالية):</b>\n📝 {entry['title']}\n🔗 {video_link}")
                                    print(f"❌ نسي البوت التحميل {probe_forgot_count} مرات، تجاوز الرابط: {entry['title']}")
                                    break
                                probe_waiting = False
                                download_started = False
                                button_clicked = False
                                button_confirm_waiting = False
                                print(f"🔄 البوت نسي التحميل السابق وبدأ من جديد (إعادة #{probe_forgot_count}/{MAX_PROBE_RESTARTS})...")

                        if info_waiting:
                            if message.id < info_msg_id:
                                continue
                            if message.id == info_msg_id and "الحصول على معلومات الفيديو، انتظر قليلاً." in msg_text:
                                continue
                            info_waiting = False

                        # 🟢 1. النجاح التام عند وصول حقوق البوت مع الفيديو
                        if "@botyoutubedownloadbot" in msg_text.lower():
                            save_to_history(v_id)
                            downloaded.add(v_id)
                            if is_archive:
                                archived_videos_found += 1
                            else:
                                new_videos_found += 1
                            push_state["videos_since_last_push"] += 1
                            is_completed = True
                            video_done = True
                            final_status = "success"
                            print(f"✅ تم استلام الفيديو بنجاح ({downloaded_quality}): {entry['title']}")
                            break

                        # 🟢 2. كشف البث المباشر (مطابقة دقيقة للإيموجي والنص بالحرف)
                        if "😐" in msg_text and "هذا البث المباشر على وشك أن يبدأ." in msg_text:
                            save_to_history(v_id)
                            downloaded.add(v_id)
                            if is_archive:
                                archived_videos_found += 1
                            else:
                                new_videos_found += 1
                            push_state["videos_since_last_push"] += 1
                            is_completed = True
                            video_done = True
                            final_status = "success"
                            print(f"🟢 بث مباشر على وشك أن يبدأ (تم اعتباره ناجحاً ومكتملاً): {entry['title']}")
                            break

                        # 🔴 3. استثناء رسالة الحجم الكبير جداً
                        if any(k in msg_text.lower() for k in ["حجمه كبير", "لا يمكن إرساله عبر التلغرام", "كبيرًا جدًا"]):
                            save_to_history(v_id)
                            downloaded.add(v_id)
                            if is_archive:
                                archived_videos_found += 1
                            else:
                                new_videos_found += 1
                            push_state["videos_since_last_push"] += 1
                            is_completed = True
                            video_done = True
                            final_status = "success"
                            report_items.append(f"⚠️ <b>تم تحميل الفيديو ولكن حجمه كبير جداً:</b>\n📝 {entry['title']}\n🔗 {video_link}")
                            print(f"⚠️ حجم كبير جداً (تم استبعاده مستقبلاً): {entry['title']}")
                            break

                        # ⏳ 4. رسالة "الحصول على معلومات الفيديو، انتظر قليلاً."
                        if "الحصول على معلومات الفيديو، انتظر قليلاً." in msg_text:
                            if not info_waiting or message.id > info_msg_id:
                                info_waiting = True
                                info_start_time = now
                                info_msg_id = message.id
                                print("⏳ تم كشف رسالة 'الحصول على معلومات الفيديو، انتظر قليلاً.' -> تجميد ضغط الأزرار وبدء مؤقت الـ 5 دقائق...")
                            continue

                        # 🔄 5. خطأ "لم أتمكن من الحصول على معلومات"
                        if "لم أتمكن من الحصول على معلومات" in msg_text:
                            if attempt < MAX_ATTEMPTS:
                                print(f"⚠️ فشل جلب المعلومات (المحاولة {attempt}/{MAX_ATTEMPTS}). جاري إعادة الإرسال...")
                                should_retry = True
                                is_completed = True
                                break
                            else:
                                is_completed = True
                                video_done = True
                                report_items.append(f"❌ <b>فشل التحميل بعد {MAX_ATTEMPTS} محاولات (تعذر الحصول على معلومات):</b>\n📝 {entry['title']}\n🔗 {video_link}")
                                print(f"❌ فشل نهائي دون حفظ في الأرشيف: {entry['title']}")
                                break

                        # 🔴 6. كشف الفشل بحضور الإيموجيات (😐 أو 😑) أو عبارات الخطأ
                        if '😐' in msg_text or '😑' in msg_text or "حدث خطأ، حاول تنزيل فيديو آخر أو استخدم البوت لاحقًا" in msg_text:
                            is_completed = True
                            video_done = True
                            report_items.append(f"❌ <b>فشل التحميل من قِبل البوت:</b>\n📝 {entry['title']}\n🔗 {video_link}")
                            print(f"❌ فشل التحميل دون حفظ في الأرشيف: {entry['title']}")
                            break

                        # 🔘 7. اختيار وضغط زر الجودة
                        if not button_clicked and message.buttons and not info_waiting:
                            detected_buttons = []
                            valid_resolutions = [144, 240, 360, 480, 576, 640, 720, 854, 1080, 1440, 2160, 4320]

                            for row in message.buttons:
                                for btn in row:
                                    btn_text = btn.text if btn.text else ""
                                    match = re.search(r'(\d+)', btn_text)
                                    if match:
                                        num_val = int(match.group(1))
                                        if num_val in valid_resolutions:
                                            detected_buttons.append((num_val, btn))

                            try:
                                if detected_buttons:
                                    detected_buttons.sort(key=lambda x: x[0], reverse=True)
                                    highest_res, btn_to_click = detected_buttons[0]
                                    downloaded_quality = f"{highest_res}p"
                                    await btn_to_click.click()
                                    print(f"🔘 تم ضغط زر الجودة ({downloaded_quality})، بانتظار تأكيد استجابة البوت ({BUTTON_CONFIRM_TIMEOUT} ثانية)...")
                                else:
                                    downloaded_quality = "زر تلقائي"
                                    await message.click(0)
                                    print(f"🔘 تم اختيار أول زر احتياطياً، بانتظار تأكيد استجابة البوت ({BUTTON_CONFIRM_TIMEOUT} ثانية)...")
                            except Exception as click_err:
                                print(f"⚠️ تنبيه أثناء ضغط الزر (سيتم التحقق خلال {BUTTON_CONFIRM_TIMEOUT} ثانية): {click_err}")

                            button_clicked = True
                            button_confirm_waiting = True
                            button_click_time = time.time()
                            button_msg_id = message.id
                            button_msg_text = msg_text

                    except Exception as loop_err:
                        print(f"⚠️ تنبيه أثناء معالجة رسالة البوت: {loop_err}")

                    if is_completed:
                        break
            finally:
                active_queue_ref["queue"] = None

            if time_limit_reached:
                return "time_limit"

            if should_retry:
                await asyncio.sleep(3)
                continue

            if video_done:
                break

        # ☁️ رفع تلقائي دوري لـ history.txt كل AUTO_PUSH_INTERVAL فيديو جديد
        if push_state["videos_since_last_push"] >= AUTO_PUSH_INTERVAL:
            print(f"☁️ [رفع تلقائي دوري] تم حفظ {push_state['videos_since_last_push']} فيديو جديد، جاري الرفع إلى GitHub...")
            pushed = await push_history_to_github_async(trigger_label="رفع تلقائي دوري", notify_empty=False)
            if pushed:
                downloaded.update(get_downloaded_links())
                downloaded.difference_update(removed_history_ids)
                push_state["videos_since_last_push"] = 0

        return final_status

    try:
        # ================= المرحلة الأولى: فحص الفيديوهات الجديدة لجميع القنوات (الأولوية القصوى) =================
        for idx, channel_line in enumerate(channels, 1):
            if (new_videos_found + archived_videos_found) >= MAX_VIDEOS_PER_RUN or time_limit_reached or quota_exceeded:
                break

            channel_id = extract_channel_id_from_line(channel_line)

            if channel_id in session_removed_channel_ids or channel_line in session_removed_channel_ids:
                print(f"🗑️ تم تخطي القناة المحذوفة أثناء التشغيل: {channel_id}")
                continue

            print(f"\n📡 [{idx}/{len(channels)}] جاري جلب أحدث 50 فيديو للقناة: {channel_id}")

            if channel_id.startswith('UC'):
                uploads_playlist_id = 'UU' + channel_id[2:]
            else:
                uploads_playlist_id = channel_id

            api_url = f"https://www.googleapis.com/youtube/v3/playlistItems?part=snippet&playlistId={uploads_playlist_id}&maxResults=50&key={youtube_api_key}"

            try:
                req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0'})
                loop = asyncio.get_running_loop()
                json_bytes = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req, timeout=15).read())
                api_data = json.loads(json_bytes.decode('utf-8'))

                entries = []
                for item in api_data.get('items', []):
                    snippet = item.get('snippet', {})
                    video_id = snippet.get('resourceId', {}).get('videoId')
                    title = snippet.get('title', 'محتوى بدون عنوان')
                    if video_id:
                        entries.append({'title': title, 'id': video_id, 'link': f"https://www.youtube.com/watch?v={video_id}"})

                successful_channels += 1
            except urllib.error.HTTPError as http_err:
                err_body = ""
                try:
                    err_body = http_err.read().decode('utf-8', errors='ignore')
                except Exception:
                    pass

                if http_err.code == 403 and any(k in err_body for k in ("quotaExceeded", "dailyLimitExceeded")):
                    quota_exceeded = True
                    quota_stopped_at = f"[{idx}/{len(channels)}] {channel_id}"
                    print(f"🛑 تم استنفاد حصة YouTube API اليومية عند القناة {quota_stopped_at}. إيقاف فحص القنوات فوراً!")
                    break

                print(f"❌ خطأ HTTP في القناة ({channel_id}): {http_err}")
                failed_channels += 1
                channel_display = format_channel_link(channel_line, channel_id)
                failed_channels_list.append(f"• <b>[{idx}]</b> {channel_display}\n  ↳ السبب: <code>{http_err}</code>")
                continue
            except Exception as api_error:
                print(f"❌ خطأ في القناة أو صيغة الرابط خاطئة: {api_error}")
                failed_channels += 1
                channel_display = format_channel_link(channel_line, channel_id)
                failed_channels_list.append(f"• <b>[{idx}]</b> {channel_display}\n  ↳ السبب: <code>{api_error}</code>")
                continue

            if not entries: continue

            # المعالجة من الأحدث إلى الأقدم
            for entry in entries:
                if (time.time() - script_start_time) > MAX_RUN_TIME:
                    time_limit_reached = True
                    break

                if (new_videos_found + archived_videos_found) >= MAX_VIDEOS_PER_RUN:
                    break

                if entry['id'] in downloaded:
                    continue

                await download_single_video(entry, is_archive=False)

                if time_limit_reached:
                    break

                await asyncio.sleep(2)

        # ================= المرحلة الثانية: الأرشفة بالتقسيط للقنوات المطلوبة يدوياً =================
        archive_queue = read_archive_queue_file()
        if (
            archive_queue
            and not time_limit_reached
            and not quota_exceeded
            and (new_videos_found + archived_videos_found) < MAX_VIDEOS_PER_RUN
            and archived_videos_found < ARCHIVE_MAX_TOTAL_PER_RUN
        ):
            print(f"\n📦 [مرحلة الأرشفة بالتقسيط] بدء معالجة {len(archive_queue)} قناة في طابور الأرشفة...")

            for a_idx, archive_line in enumerate(archive_queue, 1):
                if (
                    time_limit_reached
                    or quota_exceeded
                    or (new_videos_found + archived_videos_found) >= MAX_VIDEOS_PER_RUN
                    or archived_videos_found >= ARCHIVE_MAX_TOTAL_PER_RUN
                ):
                    break

                channel_id = extract_channel_id_from_line(archive_line)
                if channel_id in session_removed_archive_ids or archive_line in session_removed_archive_ids:
                    print(f"🛑 تم تخطي القناة الملغاة من الأرشفة أثناء التشغيل: {channel_id}")
                    continue

                remaining_total_archive = min(
                    ARCHIVE_MAX_TOTAL_PER_RUN - archived_videos_found,
                    MAX_VIDEOS_PER_RUN - (new_videos_found + archived_videos_found)
                )
                remaining_for_channel = min(ARCHIVE_BATCH_PER_CHANNEL, remaining_total_archive)
                if remaining_for_channel <= 0:
                    break

                print(f"\n📦 [أرشفة {a_idx}/{len(archive_queue)}] فحص صفحات القناة {channel_id} (حصة الدورة: {remaining_for_channel} فيديو)...")

                uploads_playlist_id = ('UU' + channel_id[2:]) if channel_id.startswith('UC') else channel_id
                batch_entries = []
                batch_seen_ids = set()
                next_page_token = None
                seen_tokens = set()
                pages_fetched = 0
                reached_end = False
                fetch_error = False

                while pages_fetched < MAX_ARCHIVE_PAGES_PER_CHANNEL:
                    if (time.time() - script_start_time) > MAX_RUN_TIME:
                        time_limit_reached = True
                        break

                    api_url = (
                        f"https://www.googleapis.com/youtube/v3/playlistItems"
                        f"?part=snippet&playlistId={uploads_playlist_id}&maxResults=50&key={youtube_api_key}"
                    )
                    if next_page_token:
                        api_url += f"&pageToken={urllib.parse.quote(next_page_token, safe='')}"

                    try:
                        req = urllib.request.Request(api_url, headers={'User-Agent': 'Mozilla/5.0'})
                        loop = asyncio.get_running_loop()
                        json_bytes = await loop.run_in_executor(None, lambda url=api_url: urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'}), timeout=15).read())
                        api_data = json.loads(json_bytes.decode('utf-8'))
                        pages_fetched += 1
                    except urllib.error.HTTPError as http_err:
                        err_body = ""
                        try:
                            err_body = http_err.read().decode('utf-8', errors='ignore')
                        except Exception:
                            pass

                        if http_err.code == 403 and any(k in err_body for k in ("quotaExceeded", "dailyLimitExceeded")):
                            quota_exceeded = True
                            quota_stopped_at = f"[أرشفة] {channel_id}"
                            print(f"🛑 تم استنفاد حصة YouTube API اليومية أثناء أرشفة القناة {channel_id}. إيقاف فوري!")
                            break

                        print(f"❌ خطأ HTTP أثناء أرشفة القناة ({channel_id}): {http_err}")
                        failed_channels_list.append(f"• <b>[أرشفة]</b> {format_channel_link(archive_line, channel_id)}\n  ↳ السبب: <code>{http_err}</code>")
                        fetch_error = True
                        break
                    except Exception as api_error:
                        print(f"❌ خطأ أثناء أرشفة القناة ({channel_id}): {api_error}")
                        failed_channels_list.append(f"• <b>[أرشفة]</b> {format_channel_link(archive_line, channel_id)}\n  ↳ السبب: <code>{api_error}</code>")
                        fetch_error = True
                        break

                    items = api_data.get('items', [])
                    cutoff_mid_page = False
                    for item in items:
                        snippet = item.get('snippet', {})
                        video_id = snippet.get('resourceId', {}).get('videoId')
                        title = snippet.get('title', 'محتوى بدون عنوان')
                        if video_id and video_id not in downloaded and video_id not in batch_seen_ids:
                            if len(batch_entries) >= remaining_for_channel:
                                cutoff_mid_page = True
                                break
                            batch_seen_ids.add(video_id)
                            batch_entries.append({
                                'title': title,
                                'id': video_id,
                                'link': f"https://www.youtube.com/watch?v={video_id}"
                            })

                    if cutoff_mid_page:
                        break

                    next_page_token = api_data.get('nextPageToken')
                    if not next_page_token:
                        reached_end = True
                        break

                    if len(batch_entries) >= remaining_for_channel:
                        break

                    if next_page_token in seen_tokens:
                        break
                    seen_tokens.add(next_page_token)

                if quota_exceeded or time_limit_reached:
                    break
                if fetch_error:
                    continue

                if not batch_entries:
                    if reached_end:
                        current_archive = [l for l in read_archive_queue_file() if extract_channel_id_from_line(l) != channel_id]
                        write_archive_queue_file(current_archive)
                        pending_removed_archive_ids.add(channel_id)
                        completed_archive_channels.append(channel_id)
                        archive_queue_dirty = True
                        print(f"🏁 [أرشفة] اكتملت أرشفة القناة بالكامل وتمت إزالتها من الطابور: {channel_id}")
                    continue

                print(f"📦 [أرشفة] تم تجهيز {len(batch_entries)} فيديو قديم من القناة {channel_id} (بعد فحص {pages_fetched} صفحة).")
                all_batch_succeeded = True
                processed_in_batch = 0

                for entry in batch_entries:
                    if (
                        time_limit_reached
                        or channel_id in session_removed_archive_ids
                        or (new_videos_found + archived_videos_found) >= MAX_VIDEOS_PER_RUN
                        or archived_videos_found >= ARCHIVE_MAX_TOTAL_PER_RUN
                    ):
                        break

                    res = await download_single_video(entry, is_archive=True)
                    processed_in_batch += 1
                    if res not in ("success", "already_downloaded"):
                        all_batch_succeeded = False

                    if time_limit_reached:
                        break

                    await asyncio.sleep(2)

                if (
                    reached_end
                    and all_batch_succeeded
                    and processed_in_batch == len(batch_entries)
                    and not time_limit_reached
                    and channel_id not in session_removed_archive_ids
                ):
                    current_archive = [l for l in read_archive_queue_file() if extract_channel_id_from_line(l) != channel_id]
                    write_archive_queue_file(current_archive)
                    pending_removed_archive_ids.add(channel_id)
                    completed_archive_channels.append(channel_id)
                    archive_queue_dirty = True
                    print(f"🏁 [أرشفة] اكتملت أرشفة القناة بالكامل وتمت إزالتها من الطابور: {channel_id}")

    finally:
        # ☁️ حفظ ختامي مضمون حتى عند انتهاء الوقت أو نفاد الحصة أو حدوث خطأ مفاجئ
        print("☁️ [حفظ ختامي] جاري التأكد من رفع آخر نسخة من history.txt إلى GitHub...")
        pushed = await push_history_to_github_async(trigger_label="رفع ختامي تلقائي", notify_empty=False)
        if pushed:
            push_state["videos_since_last_push"] = 0

        if archive_queue_dirty:
            print(f"☁️ [حفظ ختامي] جاري رفع تحديث طابور الأرشفة {ARCHIVE_QUEUE_FILE} إلى GitHub...")
            await push_archive_queue_to_github_async(trigger_label="تحديث طابور الأرشفة (ختامي)")

    # 📊 صياغة وإرسال التقرير الإحصائي الشامل
    if quota_exceeded:
        status_msg = "🛑 تم التوقف مبكراً بسبب نفاد حصة YouTube API اليومية"
    elif time_limit_reached:
        status_msg = "⚠️ تم التوقف جزئياً لحماية الوقت"
    else:
        status_msg = "بنجاح كامل"

    remaining_archive_count = len(read_archive_queue_file())

    detailed_summary = (
        f"📊 <b>تقرير تفصيلي لإنهاء الدورة ({status_msg}):</b>\n\n"
        f"📋 إجمالي القنوات في القائمة: <code>{len(channels)}</code>\n"
        f"✅ قنوات تم فحصها بنجاح تام: <code>{successful_channels}</code>\n"
        f"❌ قنوات فشلت (روابط خاطئة أو مشاكل ID): <code>{failed_channels}</code>\n"
        f"🔥 فيديوهات جديدة تم إرسالها ومعالجتها: <code>{new_videos_found}</code>"
    )
    if archived_videos_found > 0 or completed_archive_channels or remaining_archive_count > 0:
        detailed_summary += (
            f"\n📦 فيديوهات قديمة تم أرشفتها بالتقسيط: <code>{archived_videos_found}</code>"
            f"\n⏳ قنوات متبقية في طابور الأرشفة: <code>{remaining_archive_count}</code>"
        )
        if completed_archive_channels:
            done_links = "\n".join(f"• https://www.youtube.com/channel/{cid}" for cid in completed_archive_channels)
            detailed_summary += f"\n🏁 <b>قنوات اكتملت أرشفتها بالكامل ({len(completed_archive_channels)}):</b>\n{done_links}"

    if quota_exceeded:
        remaining_channels = max(0, len(channels) - successful_channels - failed_channels)
        detailed_summary += (
            f"\n🛑 توقف عند: <code>{quota_stopped_at}</code>"
            f"\n⏸️ قنوات لم تُفحص بسبب نفاد الحصة: <code>{remaining_channels}</code>"
        )

    await send_safe_message(second_account, detailed_summary, parse_mode='html')

    # ❌ رسالة منفصلة بالقنوات التي فشلت
    if failed_channels_list:
        fc_header = f"❌ <b>قائمة القنوات التي فشلت ({len(failed_channels_list)}):</b>\n\n"
        fc_chunk = fc_header

        for item in failed_channels_list:
            if len(fc_chunk) + len(item) + 2 > 3800:
                await send_safe_message(second_account, fc_chunk, parse_mode='html')
                fc_chunk = fc_header + item + "\n\n"
            else:
                fc_chunk += item + "\n\n"

        if fc_chunk != fc_header:
            await send_safe_message(second_account, fc_chunk, parse_mode='html')

    if report_items:
        header = "📊 <b>تقرير الحالات الخاصة والروابط الفاشلة:</b>\n\n"
        current_chunk = header

        for item in report_items:
            if len(current_chunk) + len(item) + 2 > 3800:
                await send_safe_message(second_account, current_chunk, parse_mode='html')
                current_chunk = header + item + "\n\n"
            else:
                current_chunk += item + "\n\n"

        if current_chunk != header:
            await send_safe_message(second_account, current_chunk, parse_mode='html')

with client:
    client.loop.run_until_complete(main())
