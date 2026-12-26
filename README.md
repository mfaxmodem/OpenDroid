# OpenDroid

**جایگزین رایگان و متن‌باز MacDroid برای macOS** — گوشی اندروید را مثل یک دیسک معمولی در Finder مانت می‌کند و می‌توانید فایل‌ها را دوطرفه کپی کنید، بدون اشتراک، بدون حساب کاربری و بدون ارسال هیچ داده‌ای به اینترنت.

A free, open-source (MIT) Android file transfer and Finder-mount utility for macOS. It uses ADB (USB and Wi-Fi) and MTP, mounts the phone through the WebDAV client built into macOS (`mount_webdav`), and needs no kernel extensions, no macFUSE and no paid license.

📘 **راهنمای کامل نصب، اتصال، مانت و عیب‌یابی (فارسی و انگلیسی): [GUIDE.md](GUIDE.md)**

📘 **Full guide: install, connect, mount and troubleshooting (Persian and English): [GUIDE.md](GUIDE.md)**

![OpenDroid](docs/screenshots/02-device.png)

## قابلیت‌ها

- **مانت در Finder** با `mount_webdav` خود macOS (بدون kext و بدون macFUSE) در `~/OpenDroid/Volumes/<نام گوشی>`. پیش‌فرض **read-only** است و با یک تیک به **read & write** تبدیل می‌شود؛ تغییر حالت روی حجم مانت‌شده هم فوری انجام می‌شود (remount).
- **دو روش اتصال:** ADB (USB یا Wi-Fi) و MTP (فقط با کابل و حالت File Transfer، بدون نیاز به USB debugging).
- **مرور و مدیریت فایل‌ها** در پنل کنترل: پوشه‌ها، فایل‌ها، فضای آزاد، ساخت پوشه، تغییر نام، حذف، دانلود و آپلود (با نمایش پیشرفت). کشیدن و رها کردن فایل هم پشتیبانی می‌شود.
- **اتصال Wi-Fi**: جفت‌سازی با کد (Android 11+)، اتصال به گوشی جفت‌شده، و تبدیل گوشی USB به Wi-Fi.
- **چند حجم و چند دستگاه:** هر دستگاه می‌تواند یک حجم جدا در Finder داشته باشد؛ برای ADB: حافظهٔ داخلی، کارت SD (خودکار شناسایی می‌شود) و کل دستگاه؛ برای MTP: انتخاب Storage (حافظهٔ داخلی یا کارت SD).
- **Activity log** زنده برای دیدن کارهایی که انجام می‌شود.
- **CLI کامل** (`opendroid devices|ls|pull|push|mount|serve|unmount|pair|connect|wifi|web`).
- رابط کاربری محلی: سرور فقط روی `127.0.0.1` گوش می‌دهد، هیچ تله‌متری و هیچ اتصال خارجی وجود ندارد.

![Wi-Fi](docs/screenshots/05-wifi.png)

## اجرا

فایل نصبی `dist/OpenDroid-1.0.0.dmg` هم در پوشهٔ پروژه هست و هم در مخزن GitHub:

```bash
open dist/OpenDroid-1.0.0.dmg   # فایل نصبی: OpenDroid را به Applications بکشید
open dist/OpenDroid.app         # یا اپ را مستقیم اجرا کنید (با اسکریپت ساخت ساخته می‌شود)
```

از سورس، یا بعد از clone از GitHub (فایل DMG در `dist/` هست، ولی `OpenDroid.app` را باید بسازید):

```bash
python3 -m opendroid            # پنل کنترل را در مرورگر باز می‌کند
python3 -m opendroid web --port 8765 --no-open
bash scripts/build_app.sh       # ساخت dist/OpenDroid.app و dist/OpenDroid-1.0.0.dmg
```

پیش‌نیاز: macOS 11 یا جدیدتر با Python 3.9 سیستم (`/usr/bin/python3`). هیچ بستهٔ pip یا Homebrew لازم نیست؛ ابزارهای `adb` و کتابخانه‌های `libmtp`/`libusb` داخل `vendor/` همراه برنامه هستند.

> پنل کنترل یک صفحهٔ وب محلی است که با `OpenDroid.app` در مرورگر پیش‌فرض باز می‌شود. با دکمهٔ «Quit OpenDroid» (پایین نوار کناری) یا بستن ترمینال، همهٔ حجم‌ها unmount و سرور خاموش می‌شود. اگر برنامه را دوباره باز کنید و نمونهٔ قبلی هنوز در حال اجرا باشد، همان پنل باز می‌شود.

## راهنمای اتصال گوشی

1. **USB (MTP):** کابل را وصل کنید، گوشی را باز کنید و حالت USB را روی «File Transfer / انتقال فایل» بگذارید.
2. **USB (ADB):** Developer options → USB debugging را روشن کنید و پیام «Allow USB debugging» را روی گوشی تأیید کنید.
3. **Wi-Fi (Android 11+):** در گوشی Wireless debugging را روشن کنید. در OpenDroid روی «Wi-Fi pairing / connect…» بزنید، آدرس:پورت و کد ۶ رقمی را وارد کنید، Pair را بزنید، سپس IP و پورتی که در صفحهٔ Wireless debugging نشان داده می‌شود را در بخش Connect وارد کنید.
4. **Wi-Fi (Android 10 و قدیمی‌تر):** گوشی را با USB وصل کنید و از بخش سوم همان پنجره «Switch to Wi-Fi» را بزنید.

بعد از اتصال، گوشی را از نوار کناری انتخاب کنید. با زدن «Mount in Finder» حجم در `~/OpenDroid/Volumes/` ساخته می‌شود و در Finder ظاهر می‌شود. یک تیک «Allow Finder to add, change and delete files» برای حالت read & write کافی است.

## خط فرمان

```bash
python3 -m opendroid devices                       # لیست دستگاه‌ها (ADB و MTP)
python3 -m opendroid ls <serial> /sdcard/DCIM      # لیست پوشه
python3 -m opendroid pull <serial> /sdcard/DCIM/photo.jpg ./photo.jpg
python3 -m opendroid push <serial> ./file.txt /sdcard/Download/file.txt
python3 -m opendroid mount --serial <serial> --rw  # مانت تا Ctrl-C (--root / برای کل دیسک)
python3 -m opendroid mount --mtp 0 --name "My Phone"
python3 -m opendroid mount --demo ~/Pictures --name Pictures   # آزمایش بدون گوشی
python3 -m opendroid pair 192.168.1.50:37123 123456
python3 -m opendroid connect 192.168.1.50:37099
python3 -m opendroid wifi <serial>
python3 -m opendroid unmount ~/OpenDroid/Volumes/Pixel-7
```

## معماری

```
پنل وب محلی (127.0.0.1) ─┐
                          ├─ AppState ── Backend: AdbBackend | MtpBackend | LocalBackend
CLI ─────────────────────┘                   │
                                             ├─ سرور WebDAV داخلی روی 127.0.0.1 (فقط loopback)
                                             └─ /sbin/mount_webdav -S ── حجم در Finder
```

- `opendroid/adb.py` — پوشش روی `vendor/platform-tools/adb` (دستگاه‌ها، مشخصات، shell، push/pull، pair/connect/tcpip).
- `opendroid/filesystem.py` — لایهٔ یکسان برای فایل‌ها: `AdbBackend` (لیست تک‌دستوری، خواندن جریانی با `tail|head`، آپلود اتمیک با فایل موقت و `mv`)، `LocalBackend`.
- `opendroid/mtp.py` — بارگذاری `libmtp` با `ctypes` (کشف دستگاه، Storage، خواندن/نوشتن/ساخت/حذف).
- `opendroid/webdav.py` — سرور WebDAV (OPTIONS/PROPFIND/GET Range/PUT/MKCOL/DELETE/MOVE/COPY/LOCK/PROPPATCH) با پشتیبانی از فایل‌های متادیتای Finder.
- `opendroid/mounter.py` — اجرای `mount_webdav`، مدیریت unmount و حالت read-only/read-write.
- `opendroid/webserver.py` و `opendroid/webui/index.html` — پنل کنترل و API محلی.
- `opendroid/cli.py` — خط فرمان.

## تست‌ها

```bash
python3 -m unittest tests.test_core                               # ۲۳ تست: ADB/WebDAV/Local/MTP
PYTHONPATH=tests python3 -m unittest tests.test_mount_integration # ۴ تست: مانت واقعی WebDAV
python3 -m unittest tests.test_webserver                          # ۹ تست: API پنل + مانت/remount/unmount
```

تست‌ها از یک `tests/fake_adb.py` روی پوشهٔ موقت استفاده می‌کنند و به گوشی واقعی دست نمی‌زنند.

## محدودیت‌ها (صادقانه)

- پنل کنترل یک **رابط وب محلی در مرورگر** است (با `OpenDroid.app` باز می‌شود)، نه یک پنجرهٔ بومی AppKit؛ در عوض روی هر macOS با Python 3.9 سیستم بدون هیچ وابستگی اجرا می‌شود.
- **MTP با گوشی واقعی تست نشد**، چون MacDroid روی این سیستم در حال اجرا بود و گوشی را در اختیار داشت؛ باز کردن Storage توسط libmtp در آن شرایط خطای «Get Storage information failed» داد. کشف دستگاه و باز شدن هندل MTP تست شده است. برای استفاده هم‌زمان با MacDroid، MTP را از داخل خود OpenDroid یا MacDroid استفاده کنید (نه هر دو هم‌زمان).
- قابلیت‌های MacDroid که در این نسخه نیستند: درایور بومی macOS (File Provider) و macFUSE، جفت‌سازی با QR، رمزگذاری پوشه‌ها، آیکن نوار منو، مانت خودکار هنگام ورود به سیستم، پشتیبانی AppleScript.
- دانلود از پنل در مرورگرهای معمول (Chrome/Safari) کار می‌کند؛ اگر مرورگر پیش‌فرض شما دانلود را مسدود کرده باشد، فایل را از طریق حجم مانت‌شده در Finder بردارید.
- اپ و DMG با امضای موقت (ad-hoc) ساخته می‌شوند؛ روی مک دیگر بار اول macOS هشدار «توسعه‌دهندهٔ ناشناس» می‌دهد که با راست‌کلیک → Open باز می‌شود. حذف کامل این هشدار به حساب Apple Developer و notarization نیاز دارد.
- فقط روی macOS arm64 با Python 3.9.6 تست شده است.

## لایسنس

کد پروژه با مجوز **MIT** منتشر می‌شود (فایل `LICENSE`). ابزارهای همراه در `vendor/` مجوز خودشان را دارند: `adb` (Apache 2.0)، `libmtp` و `libusb` (LGPL-2.1-or-later). OpenDroid هیچ کدی از MacDroid یا هیچ محصول تجاری دیگری ندارد و از پروتکل‌های عمومی ADB، MTP و WebDAV استفاده می‌کند.
