import os
import asyncio
import json
import time
import re  # مكتبة الريجكس لاستخراج الأرقام الصافية وتجاوز الإيموجيات
import urllib.request
import urllib.error
import subprocess  # لتنفيذ أوامر git المباشرة داخل GitHub Actions
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import RPCError

# --- دالة مساعدة لتحويل المعرفات ---
def parse_entity(val):
    if not val:
        return None
    val_str = str(val).strip()
    if val_str.isdigit() or (val_str.startswith('-') and val_str[1:].isdigit()):
        return int(val_str)
    return val_str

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

    # 2. دعم لصق الـ ID مباشرة (في سطر مستقل أو بعد كلمة تجاهل مباشرة)
    for line in text.splitlines():
        clean_line = line.strip()
        if clean_line.startswith("تجاهل"):
            clean_line = clean_line[len("تجاهل"):].lstrip(" :-\t")
        if re.fullmatch(r'[A-Za-z0-9_-]{11}', clean_line) and clean_line not in seen:
            seen.add(clean_line)
            ids.append(clean_line)

    return ids

# --- جلب البيانات من البيئة ---
api_id = int(os.environ.get('API_ID', 0))
api_hash = os.environ.get('API_HASH', 'hash')
session_string = os.environ.get('TELEGRAM_SESSION', '')
youtube_api_key = os.environ.get('YOUTUBE_API_KEY', '')

target_bot = parse_entity(os.environ.get('TARGET_BOT', ''))
second_account = parse_entity(os.environ.get('SECOND_ACCOUNT', ''))

# ----------------------------------------------------------------------
client = TelegramClient(StringSession(session_string), api_id, api_hash)
git_push_lock = asyncio.Lock()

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
    with open('history.txt', 'a', encoding='utf-8') as f:
        f.write(video_id + '\n')

async def send_safe_message(entity, text, parse_mode='html'):
    """دالة مساعدة لإرسال الرسائل وتفادي انهيار السكربت عند خطأ الصلاحيات"""
    if not entity:
        print("⚠️ لم يتم تحديد المستلم للإرسال.")
        return False
    try:
        await client.send_message(entity, text, parse_mode=parse_mode)
        return True
    except RPCError as e:
        print(f"❌ خطأ تلغرام أثناء الإرسال إلى {entity}: {e}")
    except Exception as e:
        print(f"❌ خطأ غير متوقع أثناء الإرسال إلى {entity}: {e}")
    return False

async def push_history_to_github_async(trigger_label="تعديل السجل", notify_empty=True):
    """تنظيف، فرز، ورفع history.txt فورياً إلى GitHub مع إرسال إشعار تلغرام"""
    async with git_push_lock:
        try:
            # 1. التنظيف والفرز المحلي أولاً
            clean_and_sort_history()

            # 2. إعداد بيانات المستخدم لـ Git
            subprocess.run(["git", "config", "user.email", "actions@github.com"], check=True)
            subprocess.run(["git", "config", "user.name", "GitHub Actions"], check=True)

            # 3. جلب النسخة البعيدة من GitHub ودمج المحتويين لضمان عدم ضياع أي رابط
            subprocess.run(["git", "fetch", "origin", "main"], check=False)
            try:
                remote_history = subprocess.check_output(
                    ["git", "show", "origin/main:history.txt"],
                    stderr=subprocess.DEVNULL, text=True
                )
                remote_ids = {line.strip() for line in remote_history.splitlines() if line.strip()}
                local_ids = get_downloaded_links()
                all_ids = sorted(list(remote_ids.union(local_ids)))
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
                print("ℹ️ السجل على GitHub محدث ومفرز سلفاً ولا توجد تغييرات جديدة.")
                if notify_empty:
                    await send_safe_message(second_account, f"ℹ️ <b>{trigger_label}:</b> لا توجد تغييرات جديدة لرفعها، السجل محدث سلفاً.")
                return True

            # 5. الرفع المباشر إلى GitHub
            push_res = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
            if push_res.returncode == 0:
                print(f"🚀 [{trigger_label}] تم تنظيف السجل، فرزه أبجدياً، ورفعه بنجاح إلى GitHub!")
                await send_safe_message(second_account, f"✅ <b>[{trigger_label}]</b> تم تعديل ورفع سجل <code>history.txt</code> بنجاح إلى GitHub!")
                return True
            else:
                # محاولة احتياطية بإجبار الدمج في حال وجود تعارض بسيط
                subprocess.run(["git", "pull", "origin", "main", "--rebase", "-X", "ours"], check=False)
                push_retry = subprocess.run(["git", "push", "origin", "HEAD:main"], capture_output=True, text=True)
                if push_retry.returncode == 0:
                    await send_safe_message(second_account, f"✅ <b>[{trigger_label}]</b> تم تعديل ورفع السجل بنجاح إلى GitHub بعد حل التنسيق!")
                    return True
                else:
                    raise Exception(push_retry.stderr)

        except Exception as e:
            err_msg = f"⚠️ <b>[{trigger_label}] تعذر الرفع الفوري لسجل history.txt إلى GitHub:</b>\n<code>{str(e)}</code>"
            print(err_msg)
            await send_safe_message(second_account, err_msg)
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

    print("🚀 بدء التشغيل بدعم الأحداث الفورية (Events) والرفع والدمج المباشر لـ history.txt...")

    if not youtube_api_key or not target_bot or not second_account:
        print("❌ خطأ حرج: لم يتم العثور على بعض المتغيرات السرية في البيئة!")
        return

    if not os.path.exists('channels.txt'):
        print("❌ خطأ حرج: ملف channels.txt غير موجود!")
        return

    # حلّ كيانات المحادثات مسبقاً لضمان مطابقة الأحداث بدقة
    try:
        target_bot_chat = await client.get_entity(target_bot)
    except Exception:
        target_bot_chat = target_bot

    try:
        second_account_chat = await client.get_entity(second_account)
    except Exception:
        second_account_chat = second_account

    # تنظيف وتنسيق السجل الحالي عند بدء التشغيل
    downloaded = clean_and_sort_history()

    with open('channels.txt', 'r', encoding='utf-8') as f:
        channels = [line.strip() for line in f if line.strip()]

    new_videos_found = 0
    MAX_VIDEOS_PER_RUN = 1000
    push_state = {"videos_since_last_push": 0}

    successful_channels = 0
    failed_channels = 0
    failed_channels_list = []

    report_items = []
    time_limit_reached = False
    quota_exceeded = False
    quota_stopped_at = ""

    # 🚫 فحص أوامر "تجاهل" المرسلة من الحساب الثاني أثناء توقف السكربت (قبل بدء الفحص)
    try:
        startup_ignored_ids = []
        async for msg in client.iter_messages(second_account_chat, limit=50):
            if msg.out:
                continue
            txt = (msg.raw_text or "").strip()
            if txt.startswith("تجاهل"):
                for vid in extract_youtube_ids(txt):
                    if vid not in downloaded:
                        save_to_history(vid)
                        downloaded.add(vid)
                        startup_ignored_ids.append(vid)

        if startup_ignored_ids:
            print(f"🚫 [تجاهل يدوي عند البدء] تم استبعاد {len(startup_ignored_ids)} فيديو وإضافتها للسجل كناجحة.")
            pushed = await push_history_to_github_async(trigger_label="تجاهل يدوي (عند البدء)", notify_empty=False)
            if pushed:
                downloaded.update(get_downloaded_links())
                push_state["videos_since_last_push"] = 0
            ids_preview = "\n".join(f"• <code>{vid}</code>" for vid in startup_ignored_ids[:20])
            more_note = f"\n... و <code>{len(startup_ignored_ids) - 20}</code> أخرى." if len(startup_ignored_ids) > 20 else ""
            await send_safe_message(
                second_account,
                f"🚫 <b>تم تنفيذ أوامر التجاهل اليدوي بنجاح:</b>\n"
                f"تمت إضافة <code>{len(startup_ignored_ids)}</code> فيديو إلى <code>history.txt</code> ولن تُعاد مجدداً:\n{ids_preview}{more_note}"
            )
    except Exception as ignore_scan_err:
        print(f"⚠️ تنبيه أثناء فحص أوامر التجاهل عند البدء: {ignore_scan_err}")

    # 🔘 استقبال أوامر الحساب الثاني ("عدل التاريخ الان" و "تجاهل") بشكل فوري
    async def handle_second_account_command(event):
        msg_text = (event.raw_text or "").strip()
        if "عدل التاريخ الان" in msg_text:
            print("📩 تم استلام أمر 'عدل التاريخ الان' من الحساب الثاني، جاري الرفع...")
            pushed = await push_history_to_github_async(trigger_label="أمر يدوي من الحساب الثاني", notify_empty=True)
            if pushed:
                downloaded.update(get_downloaded_links())
                push_state["videos_since_last_push"] = 0
        elif msg_text.startswith("تجاهل"):
            extracted = extract_youtube_ids(msg_text)
            if not extracted:
                await send_safe_message(second_account, "⚠️ <b>أمر تجاهل:</b> لم يتم العثور على روابط يوتيوب صالحة في رسالتك.")
                return

            newly_ignored = []
            for vid in extracted:
                if vid not in downloaded:
                    save_to_history(vid)
                    downloaded.add(vid)
                    newly_ignored.append(vid)

            if not newly_ignored:
                await send_safe_message(second_account, "ℹ️ <b>أمر تجاهل:</b> جميع الفيديوهات المرسلة موجودة مسبقاً في السجل.")
                return

            print(f"🚫 [تجاهل يدوي فوري] تم استبعاد {len(newly_ignored)} فيديو وإضافتها للسجل.")
            pushed = await push_history_to_github_async(trigger_label="تجاهل يدوي فوري", notify_empty=False)
            if pushed:
                downloaded.update(get_downloaded_links())
                push_state["videos_since_last_push"] = 0
            ids_preview = "\n".join(f"• <code>{vid}</code>" for vid in newly_ignored[:20])
            more_note = f"\n... و <code>{len(newly_ignored) - 20}</code> أخرى." if len(newly_ignored) > 20 else ""
            await send_safe_message(
                second_account,
                f"🚫 <b>تم التجاهل الفوري بنجاح:</b>\n"
                f"تمت إضافة <code>{len(newly_ignored)}</code> فيديو إلى <code>history.txt</code> ولن تُعاد مجدداً:\n{ids_preview}{more_note}"
            )

    client.add_event_handler(
        handle_second_account_command,
        events.NewMessage(chats=second_account_chat, incoming=True)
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

    try:
        for idx, channel_line in enumerate(channels, 1):
            if new_videos_found >= MAX_VIDEOS_PER_RUN or time_limit_reached or quota_exceeded:
                break

            channel_id_match = re.search(r'channel_id=([A-Za-z0-9_-]+)', channel_line)
            if channel_id_match:
                channel_id = channel_id_match.group(1)
            else:
                channel_id_direct = re.search(r'channel/(UC[A-Za-z0-9_-]+)', channel_line)
                if channel_id_direct:
                    channel_id = channel_id_direct.group(1)
                else:
                    channel_id = channel_line.strip()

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
                failed_channels_list.append(f"• <b>[{idx}]</b> <code>{channel_line}</code>\n  ↳ السبب: <code>{http_err}</code>")
                continue
            except Exception as api_error:
                print(f"❌ خطأ في القناة أو صيغة الرابط خاطئة: {api_error}")
                failed_channels += 1
                failed_channels_list.append(f"• <b>[{idx}]</b> <code>{channel_line}</code>\n  ↳ السبب: <code>{api_error}</code>")
                continue

            if not entries: continue

            # المعالجة من الأحدث إلى الأقدم
            for entry in entries:
                if (time.time() - script_start_time) > MAX_RUN_TIME:
                    time_limit_reached = True
                    break

                if new_videos_found >= MAX_VIDEOS_PER_RUN: break

                v_id = entry['id']
                video_link = entry['link']

                if v_id in downloaded: continue

                print(f"🔥 [فيديو جديد] معالجة: {entry['title']}")

                MAX_ATTEMPTS = 10
                video_done = False

                for attempt in range(1, MAX_ATTEMPTS + 1):
                    if (time.time() - script_start_time) > MAX_RUN_TIME:
                        time_limit_reached = True
                        break

                    # تجهيز طابور الاستقبال قبل الإرسال حتى لا يضيع أي رد سريع من البوت
                    bot_queue = asyncio.Queue()
                    active_queue_ref["queue"] = bot_queue

                    try:
                        sent_msg = await client.send_message(target_bot, video_link)
                    except Exception as e:
                        active_queue_ref["queue"] = None
                        print(f"❌ فشل إرسال الرابط للبوت ({target_bot}): {e}")
                        report_items.append(f"❌ <b>فشل إرسال الرابط إلى البوت:</b>\n<code>{str(e)}</code>\n🔗 {video_link}")
                        break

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
                                    break
                                elif timeout_reason == "info":
                                    print("⏰ مضت 5 دقائق دون أي استجابة بعد رسالة 'جلب المعلومات'. إرسال /restart وتجاوز الرابط...")
                                    await send_safe_message(target_bot, "/restart")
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
                                        await send_safe_message(target_bot, "/restart")
                                        should_retry = True
                                        is_completed = True
                                        break
                                    else:
                                        print(f"❌ لم يرد البوت على رسالة التحقق بعد {MAX_ATTEMPTS} محاولات. إرسال /restart وتجاوز الرابط...")
                                        await send_safe_message(target_bot, "/restart")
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
                                    new_videos_found += 1
                                    push_state["videos_since_last_push"] += 1
                                    is_completed = True
                                    video_done = True
                                    print(f"✅ تم استلام الفيديو بنجاح ({downloaded_quality}): {entry['title']}")
                                    break

                                # 🟢 2. كشف البث المباشر (مطابقة دقيقة للإيموجي والنص بالحرف)
                                if "😐" in msg_text and "هذا البث المباشر على وشك أن يبدأ." in msg_text:
                                    save_to_history(v_id)
                                    downloaded.add(v_id)
                                    new_videos_found += 1
                                    push_state["videos_since_last_push"] += 1
                                    is_completed = True
                                    video_done = True
                                    print(f"🟢 بث مباشر على وشك أن يبدأ (تم اعتباره ناجحاً ومكتملاً): {entry['title']}")
                                    break

                                # 🔴 3. استثناء رسالة الحجم الكبير جداً
                                if any(k in msg_text.lower() for k in ["حجمه كبير", "لا يمكن إرساله عبر التلغرام", "كبيرًا جدًا"]):
                                    save_to_history(v_id)
                                    downloaded.add(v_id)
                                    new_videos_found += 1
                                    push_state["videos_since_last_push"] += 1
                                    is_completed = True
                                    video_done = True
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
                        break

                    if should_retry:
                        await asyncio.sleep(3)
                        continue

                    if video_done:
                        break

                if time_limit_reached:
                    break

                # ☁️ رفع تلقائي دوري لـ history.txt كل AUTO_PUSH_INTERVAL فيديو جديد
                if push_state["videos_since_last_push"] >= AUTO_PUSH_INTERVAL:
                    print(f"☁️ [رفع تلقائي دوري] تم حفظ {push_state['videos_since_last_push']} فيديو جديد، جاري الرفع إلى GitHub...")
                    pushed = await push_history_to_github_async(trigger_label="رفع تلقائي دوري", notify_empty=False)
                    if pushed:
                        downloaded.update(get_downloaded_links())
                        push_state["videos_since_last_push"] = 0

                await asyncio.sleep(2)
    finally:
        # ☁️ حفظ ختامي مضمون حتى عند انتهاء الوقت أو نفاد الحصة أو حدوث خطأ مفاجئ
        print("☁️ [حفظ ختامي] جاري التأكد من رفع آخر نسخة من history.txt إلى GitHub...")
        pushed = await push_history_to_github_async(trigger_label="رفع ختامي تلقائي", notify_empty=False)
        if pushed:
            push_state["videos_since_last_push"] = 0

    # 📊 صياغة وإرسال التقرير الإحصائي الشامل
    if quota_exceeded:
        status_msg = "🛑 تم التوقف مبكراً بسبب نفاد حصة YouTube API اليومية"
    elif time_limit_reached:
        status_msg = "⚠️ تم التوقف جزئياً لحماية الوقت"
    else:
        status_msg = "بنجاح كامل"

    detailed_summary = (
        f"📊 <b>تقرير تفصيلي لإنهاء الدورة ({status_msg}):</b>\n\n"
        f"📋 إجمالي القنوات في القائمة: <code>{len(channels)}</code>\n"
        f"✅ قنوات تم فحصها بنجاح تام: <code>{successful_channels}</code>\n"
        f"❌ قنوات فشلت (روابط خاطئة أو مشاكل ID): <code>{failed_channels}</code>\n"
        f"🔥 فيديوهات جديدة تم إرسالها ومعالجتها: <code>{new_videos_found}</code>"
    )
    if quota_exceeded:
        remaining_channels = len(channels) - successful_channels - failed_channels
        detailed_summary += (
            f"\n🛑 توقف عند القناة: <code>{quota_stopped_at}</code>"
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
