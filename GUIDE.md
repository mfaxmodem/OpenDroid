# راهنمای OpenDroid · OpenDroid User Guide

[فارسی](#فارسی) · [English](#english)

---

## فارسی

### OpenDroid چیست؟

OpenDroid یک برنامهٔ رایگان و متن‌باز (مجوز MIT) برای macOS است که گوشی اندروید را مثل یک دیسک معمولی در Finder نشان می‌دهد. با آن می‌توانید فایل‌ها را بین مک و گوشی دوطرفه کپی کنید. به حساب کاربری، اشتراک، افزونهٔ هسته (kext) و macFUSE نیازی ندارد و هیچ داده‌ای به اینترنت نمی‌فرستد.

روش کار ساده است: OpenDroid با ADB (روی USB یا Wi-Fi) یا MTP به گوشی وصل می‌شود، فایل‌های گوشی را با یک سرور WebDAV محلی روی `127.0.0.1` در دسترس می‌گذارد و macOS آن را با ابزار داخلی خودش (`mount_webdav`) به‌عنوان یک حجم در Finder مانت می‌کند.

### پیش‌نیازها

- macOS 11 یا جدیدتر (این نسخه روی macOS 27.3.1 نسخهٔ arm64 تست شده است).
- Python 3.9 سیستم در `/usr/bin/python3` (همراه macOS است).
- به pip، Homebrew، Xcode یا Rust نیازی نیست. `adb` و کتابخانه‌های `libmtp` و `libusb` همراه برنامه در پوشهٔ `vendor/` هستند.

### نصب و اجرا

**۱. نصب و اجرای نسخهٔ آماده (فایل نصبی `dist/OpenDroid-1.0.0.dmg` در پوشهٔ پروژه و مخزن GitHub هست):**

```bash
open dist/OpenDroid-1.0.0.dmg     # فایل نصبی: OpenDroid را به Applications بکشید
open dist/OpenDroid.app           # یا اپ را مستقیم اجرا کنید
```

در پنجرهٔ DMG، آیکن `OpenDroid` را روی پوشهٔ `Applications` بکشید و بعد اپ را از Applications با دابل‌کلیک باز کنید. در اولین اجرا روی مک دیگر ممکن است macOS هشدار «توسعه‌دهندهٔ ناشناس» بدهد؛ راست‌کلیک → Open. برنامه پنل کنترل را در مرورگر پیش‌فرض باز می‌کند. آیکن آن در Dock نیست؛ برای بستن، دکمهٔ **Quit OpenDroid** در پایین نوار کناری پنل را بزنید.

**۲. اجرا مستقیم از سورس:**

```bash
python3 -m opendroid                      # ساختن و باز کردن پنل کنترل
python3 -m opendroid web --port 8765 --no-open   # پنل روی پورت دلخواه، بدون باز کردن مرورگر
```

**۳. ساخت دوبارهٔ اپ و DMG (برای ساخت `OpenDroid.app` یا ساختن دوبارهٔ هر دو):**

```bash
bash scripts/build_app.sh              # dist/OpenDroid.app و dist/OpenDroid-1.0.0.dmg
open dist/OpenDroid-1.0.0.dmg
```

### اتصال گوشی

گوشی را به یکی از این روش‌ها وصل کنید. نام گوشی پس از اتصال در نوار کناری پنل (بخش DEVICES) دیده می‌شود. اگر دیر ظاهر شد، **Refresh devices** را بزنید.

#### الف) USB با MTP (بدون نیاز به USB debugging)

1. کابل را به مک و گوشی وصل کنید.
2. گوشی را باز کنید و پیام USB را ببینید.
3. حالت USB را روی **File Transfer / انتقال فایل** بگذارید.
4. گوشی به‌عنوان دستگاه MTP در نوار کناری ظاهر می‌شود. از بخش **Show:** فضای ذخیره‌سازی موردنظر را انتخاب کنید.

#### ب) USB با ADB (سریع‌تر و پایدارتر)

1. در گوشی: **Settings → About phone** → هفت بار روی **Build number** بزنید تا Developer options فعال شود.
2. در **Developer options**، گزینهٔ **USB debugging** را روشن کنید.
3. گوشی را با کابل وصل کنید و پیام **Allow USB debugging** را روی گوشی تأیید کنید (تیک «Always allow» را بزنید).
4. گوشی در نوار کناری ظاهر می‌شود. در **Show:** می‌توانید «Internal storage (`/sdcard`)» را برای حافظهٔ داخلی، «SD card (`/storage/...`)» را برای کارت حافظه (اگر گوشی کارت داشته باشد خودکار شناسایی می‌شود) یا «Whole device (`/`)» را برای کل دیسک انتخاب کنید. اگر کارت SD را بعداً وارد کردید، **Refresh devices** را بزنید.

#### ج) Wi-Fi برای اندروید 11 و جدیدتر (Wireless debugging)

1. مک و گوشی را به یک شبکهٔ Wi-Fi وصل کنید.
2. در گوشی: **Developer options → Wireless debugging** را روشن کنید.
3. در OpenDroid روی **Wi-Fi pairing / connect…** بزنید.
4. در بخش **Pair**، آدرس و پورتی که زیر «Pair device with pairing code» نشان داده می‌شود (مثل `192.168.1.50:37123`) و کد ۶ رقمی را وارد کنید و **Pair** را بزنید.
5. در بخش **Connect**، آدرس و پورتی که زیر «IP address & Port» در صفحهٔ Wireless debugging است (مثل `192.168.1.50:37099`) را وارد کنید و **Connect** را بزنید.
6. گوشی در نوار کناری ظاهر می‌شود. بعد از اتصال می‌توانید کابل USB را جدا کنید.

نکته: پورت‌های Wireless debugging ممکن است هر بار عوض شوند. کد جفت‌سازی هم هر بار تازه است. اگر اتصال Wi-Fi قطع شد، دوباره Connect را بزنید.

#### د) Wi-Fi برای اندروید 10 و قدیمی‌تر

1. گوشی را با USB وصل کنید و USB debugging را روشن کنید.
2. در پنجرهٔ **Wi-Fi pairing / connect…**، بخش سوم (**Switch to Wi-Fi**) را باز کنید.
3. **Switch to Wi-Fi** را بزنید تا آدرس و پورت اتصال Wi-Fi نمایش داده شود و گوشی روی Wi-Fi قرار بگیرد. بعد از آن می‌توانید کابل را جدا کنید.

### مانت در Finder

1. گوشی را از نوار کناری انتخاب کنید.
2. در کارت **Mount in Finder**، از بخش **Show:** محدودهٔ موردنظر را انتخاب کنید (حافظهٔ داخلی، کارت SD، کل دستگاه یا Storage برای MTP).
3. حالت دسترسی را انتخاب کنید:
   - **بدون تیک** (پیش‌فرض): فقط خواندنی. Finder اجازهٔ تغییر فایل‌ها را ندارد.
   - تیک **Allow Finder to add, change and delete files (read & write)**: خواندن و نوشتن، اضافه کردن، تغییر نام و حذف از Finder.
4. **Mount in Finder** را بزنید.

حجم در مسیر زیر ساخته می‌شود و در Finder (بخش Locations/Volumes) دیده می‌شود:

```
~/OpenDroid/Volumes/<نام گوشی>
```

- با **Open in Finder** همان پوشه در Finder باز می‌شود.
- با **Unmount** حجم جدا می‌شود.
- اگر حجم مانت شده است، می‌توانید تیک read & write را وسط کار عوض کنید؛ OpenDroid حجم را خودش دوباره مانت می‌کند (remount).
- با باز کردن فایل‌ها در Finder و برنامه‌های مک (مثل QuickTime یا Preview) فایل‌ها مستقیم از گوشی خوانده می‌شوند. کپی کردن فایل از/به این حجم هم مثل یک دیسک معمولی است.

### مدیریت فایل‌ها در پنل

- تب **Browse files**: لیست پوشه‌ها و فایل‌ها با اندازه و تاریخ تغییر. با کلیک روی پوشه وارد آن می‌شوید.
  - **↑ Up**: رفتن به پوشهٔ بالاتر. **Refresh**: خواندن دوبارهٔ پوشه.
  - **Download**: دانلود فایل انتخاب‌شده در مرورگر.
  - **Upload** یا کشیدن و رها کردن فایل‌ها (drag & drop) روی لیست: آپلود به پوشهٔ باز.
  - **New folder**، **Rename**، **Delete**: ساخت پوشه، تغییر نام و حذف (حذف بعد از تأیید انجام می‌شود).
- تب **Activity log**: گزارش زندهٔ کارهای انجام‌شده. **Clear view** فقط نمایش را پاک می‌کند.
- نوار پایین صفحه وضعیت و پیشرفت آپلود/دانلود را نشان می‌دهد.
- **Quit OpenDroid**: همهٔ حجم‌ها را unmount می‌کند و سرور محلی را می‌بندد. بستن تب مرورگر کافی نیست؛ برنامه در پس‌زمینه روشن می‌ماند تا وقتی Quit را بزنید.
- اگر دوباره روی `OpenDroid.app` دابل‌کلیک کنید و نمونهٔ قبلی روشن باشد، همان پنل دوباره در مرورگر باز می‌شود.

### خط فرمان

همهٔ کارهای پنل با خط فرمان هم در دسترس است (از پوشهٔ پروژه اجرا کنید):

```bash
python3 -m opendroid devices                        # لیست دستگاه‌های ADB و MTP
python3 -m opendroid mtp                            # دستگاه‌های MTP و فضاهای ذخیره‌سازی آن‌ها
python3 -m opendroid ls <serial> /sdcard/DCIM       # لیست پوشه روی گوشی
python3 -m opendroid pull <serial> /sdcard/DCIM/a.jpg ./a.jpg   # کپی از گوشی به مک
python3 -m opendroid push <serial> ./a.txt /sdcard/Download/a.txt  # کپی از مک به گوشی
python3 -m opendroid mount --serial <serial>        # مانت تا زدن Ctrl-C
python3 -m opendroid mount --serial <serial> --rw --root /   # با اجازهٔ نوشتن و کل دیسک
python3 -m opendroid mount --mtp 0 --name "My Phone"         # مانت با MTP
python3 -m opendroid mount --demo ~/Pictures --name Pictures # آزمایش بدون گوشی
python3 -m opendroid serve --serial <serial>        # فقط سرور WebDAV، بدون مانت
python3 -m opendroid unmount ~/OpenDroid/Volumes/Pixel-7
python3 -m opendroid pair 192.168.1.50:37123 123456 # جفت‌سازی Wi-Fi (اندروید 11+)
python3 -m opendroid connect 192.168.1.50:37099     # اتصال Wi-Fi به گوشی جفت‌شده
python3 -m opendroid wifi <serial>                  # تبدیل گوشی USB به Wi-Fi (اندروید 10 و قدیمی‌تر)
python3 -m opendroid version
```

برای دیدن گزینه‌های هر دستور: `python3 -m opendroid <دستور> --help`.

### عیب‌یابی

| مشکل | راه‌حل |
| --- | --- |
| گوشی در نوار کناری نیست | گوشی را باز کنید، کابل را دوباره وصل کنید و حالت USB را روی File Transfer بگذارید. برای ADB پیام «Allow USB debugging» را روی گوشی تأیید کنید. سپس **Refresh devices** را بزنید. |
| MTP کار نمی‌کند یا خطای «Get Storage information failed» می‌دهد | یک برنامهٔ دیگر (مثلاً MacDroid) گوشی را در اختیار دارد. فقط یک برنامه در هر لحظه می‌تواند از MTP گوشی استفاده کند. آن برنامه را ببندید و دوباره **Refresh devices** را بزنید. |
| پیام «A volume is already mounted at …» | این گوشی از قبل مانت شده است. **Unmount** را بزنید یا برنامه را ببندید و دوباره باز کنید. |
| مانت در Finder انجام نمی‌شود | تب **Activity log** و فایل `~/Library/Logs/OpenDroid/app.log` را ببینید. مطمئن شوید `~/OpenDroid/Volumes` قابل نوشتن است. اگر macOS اجازهٔ دسترسی به فایل‌ها و پوشه‌ها را پرسید، تأیید کنید. |
| دانلود از پنل شروع نمی‌شود | مرورگر دانلود را مسدود کرده است. دانلود را برای `127.0.0.1` در مرورگر مجاز کنید یا فایل را از حجم مانت‌شده در Finder کپی کنید. |
| اتصال Wi-Fi قطع می‌شود یا کار نمی‌کند | مک و گوشی باید روی یک شبکه باشند. آدرس/پورت را دوباره امتحان کنید (ممکن است عوض شده باشد) یا دوباره Pair کنید. |
| دوباره باز کردن اپ، پنل را نشان نمی‌دهد | سرور را از خط فرمان اجرا کرده‌اید؟ پورت را بررسی کنید. در حالت عادی، نمونهٔ قبلی همان پنل را باز می‌کند؛ برای شروع تازه اول **Quit OpenDroid** را بزنید. |
| حجم بعد از بسته شدن ناگهانی برنامه مانده است | در ترمینال: `diskutil unmount force ~/OpenDroid/Volumes/<نام گوشی>` و بعد برنامه را دوباره باز کنید. |

### حریم خصوصی و امنیت

- سرور پنل و سرور WebDAV فقط روی `127.0.0.1` (خود مک) گوش می‌دهند و از بیرون قابل دسترسی نیستند.
- این سرورها فقط درخواست‌هایی را می‌پذیرند که از خود پنل روی همین مک آمده باشند؛ صفحه‌های وب دیگر نمی‌توانند از طریق مرورگر با OpenDroid کار کنند.
- هیچ حساب کاربری، تبلیغ، تله‌متری یا ارسال داده‌ای وجود ندارد.
- برنامه فقط با ADB، MTP و WebDAV استاندارد کار می‌کند. هیچ کدی از MacDroid یا محصولات تجاری دیگر در آن نیست.

### حذف و پاک‌سازی

1. در پنل **Quit OpenDroid** را بزنید.
2. اگر حجمی مانده است، با `diskutil unmount ~/OpenDroid/Volumes/<نام گوشی>` آن را جدا کنید.
3. `OpenDroid.app` را به Trash ببرید.
4. در صورت تمایل این پوشه‌ها را پاک کنید: `~/OpenDroid`، `~/Library/Logs/OpenDroid` و `~/Library/Caches/OpenDroid`.

### محدودیت‌های شناخته‌شده

- پنل کنترل یک صفحهٔ وب محلی در مرورگر است (با `OpenDroid.app` باز می‌شود)، نه یک پنجرهٔ بومی AppKit.
- اتصال ADB، مانت واقعی WebDAV در Finder و کپی فایل تست شده و کار می‌کند. MTP با گوشی واقعی در محیط ساخت به‌طور کامل تست نشد، چون MacDroid در حال اجرا گوشی را در اختیار داشت؛ کشف دستگاه MTP و باز شدن هندل آن تست شده است. اگر MTP کار نکرد، MacDroid را ببندید یا از حالت ADB استفاده کنید.
- این قابلیت‌های MacDroid در این نسخه نیستند: درایور بومی File Provider و macFUSE، جفت‌سازی با QR، رمزگذاری پوشه‌ها، آیکن نوار منو، مانت خودکار هنگام ورود به سیستم، پشتیبانی AppleScript.
- اپ و DMG با امضای موقت (ad-hoc) ساخته می‌شوند و notarize نشده‌اند. روی این مک بدون مشکل باز می‌شوند؛ روی مک دیگر بار اول macOS هشدار «توسعه‌دهندهٔ ناشناس» می‌دهد (راست‌کلیک → Open). حذف کامل این هشدار به حساب Apple Developer و notarization نیاز دارد.
- فقط روی macOS arm64 با Python 3.9 تست شده است.

### لایسنس و اجزای شخص ثالث

- کد OpenDroid با مجوز **MIT** منتشر می‌شود؛ متن کامل در فایل `LICENSE` است.
- `vendor/platform-tools/adb` متعلق به Android SDK Platform-Tools با مجوز Apache 2.0 است.
- `vendor/mtplibs/libmtp.9.dylib` و `vendor/mtplibs/libusb-1.0.0.dylib` با مجوز LGPL-2.1-or-later هستند. متن مجوزها در همان پوشه آمده است.

---

## English

### What is OpenDroid?

OpenDroid is a free, open-source (MIT) app for macOS that shows an Android phone as a normal disk in Finder. You can copy files between the Mac and the phone in both directions. It needs no account, no subscription, no kernel extension and no macFUSE, and it sends no data to the internet.

How it works: OpenDroid connects to the phone over ADB (USB or Wi-Fi) or MTP, serves the phone's files from a local WebDAV server on `127.0.0.1`, and macOS mounts that server as a volume with its built-in WebDAV client (`mount_webdav`).

### Requirements

- macOS 11 or later (this release was tested on macOS 27.3.1, arm64).
- The system Python 3.9 at `/usr/bin/python3` (included with macOS).
- No pip, Homebrew, Xcode or Rust is needed. `adb`, `libmtp` and `libusb` ship with the app in the `vendor/` folder.

### Install and run

**1. Install and run the built app (the installer `dist/OpenDroid-1.0.0.dmg` is in the project folder and in the GitHub repository):**

```bash
open dist/OpenDroid-1.0.0.dmg     # installer image: drag OpenDroid to Applications
open dist/OpenDroid.app           # or run the app directly
```

In the DMG window, drag `OpenDroid` onto the `Applications` folder, then double-click the app in Applications. On first launch on another Mac, macOS may warn about an unidentified developer; right-click → Open. The app opens the control panel in your default browser. It has no Dock icon; to quit, click **Quit OpenDroid** at the bottom of the panel's sidebar.

**2. Run directly from source:**

```bash
python3 -m opendroid                              # start and open the control panel
python3 -m opendroid web --port 8765 --no-open    # panel on a given port, no browser
```

**3. Build the app and the DMG again (to get `OpenDroid.app` or to rebuild both):**

```bash
bash scripts/build_app.sh              # dist/OpenDroid.app and dist/OpenDroid-1.0.0.dmg
open dist/OpenDroid-1.0.0.dmg
```

### Connect your phone

Connect the phone in one of these ways. The phone name appears in the sidebar (DEVICES) after it connects. If it does not appear, click **Refresh devices**.

#### A) USB with MTP (no USB debugging needed)

1. Connect the cable to the Mac and the phone.
2. Unlock the phone and look at the USB notification.
3. Set the USB mode to **File Transfer**.
4. The phone appears in the sidebar as an MTP device. Pick the storage you want in **Show:**.

#### B) USB with ADB (faster and more reliable)

1. On the phone: **Settings → About phone** → tap **Build number** seven times to turn on Developer options.
2. In **Developer options**, turn on **USB debugging**.
3. Connect the phone with the cable and confirm **Allow USB debugging** on the phone (tick "Always allow").
4. The phone appears in the sidebar. In **Show:** pick "Internal storage (`/sdcard`)" for the shared storage, "SD card (`/storage/...`)" for a memory card (detected automatically when the phone has one), or "Whole device (`/`)" for the whole disk. If you insert the SD card later, click **Refresh devices**.

#### C) Wi-Fi on Android 11 and newer (Wireless debugging)

1. Connect the Mac and the phone to the same Wi-Fi network.
2. On the phone: turn on **Developer options → Wireless debugging**.
3. In OpenDroid, click **Wi-Fi pairing / connect…**.
4. In **Pair**, enter the address and port shown under "Pair device with pairing code" (for example `192.168.1.50:37123`) and the 6-digit code, then click **Pair**.
5. In **Connect**, enter the address and port shown under "IP address & Port" on the Wireless debugging screen (for example `192.168.1.50:37099`), then click **Connect**.
6. The phone appears in the sidebar. You can unplug the USB cable after it connects.

Note: Wireless debugging ports can change each time, and the pairing code is new every time. If the Wi-Fi link drops, click Connect again.

#### D) Wi-Fi on Android 10 and older

1. Connect the phone by USB with USB debugging on.
2. Open the **Wi-Fi pairing / connect…** window and select the third section (**Switch to Wi-Fi**).
3. Click **Switch to Wi-Fi**. OpenDroid shows the Wi-Fi address and port and moves the phone to Wi-Fi. You can unplug the cable after that.

### Mount in Finder

1. Pick the phone in the sidebar.
2. In the **Mount in Finder** card, choose what to show in **Show:** (internal storage, SD card, whole device, or a storage on MTP).
3. Choose the access mode:
   - **Box not ticked** (default): read-only. Finder cannot change files.
   - Tick **Allow Finder to add, change and delete files (read & write)**: read and write, add, rename and delete from Finder.
4. Click **Mount in Finder**.

The volume is created at this path and appears in Finder (Locations/Volumes):

```
~/OpenDroid/Volumes/<phone name>
```

- **Open in Finder** opens the folder in Finder.
- **Unmount** detaches the volume.
- While the volume is mounted, you can change the read & write check box; OpenDroid remounts the volume by itself.
- Files open in Finder and Mac apps (such as QuickTime or Preview) are read straight from the phone. Copying files to and from the volume works like any normal disk.

### Manage files in the panel

- **Browse files** tab: lists folders and files with size and date. Click a folder to open it.
  - **↑ Up**: go to the parent folder. **Refresh**: reload the folder.
  - **Download**: download the selected file in the browser.
  - **Upload**, or drag and drop files onto the list: upload to the open folder.
  - **New folder**, **Rename**, **Delete**: create a folder, rename, and delete (delete asks for confirmation first).
- **Activity log** tab: a live report of what OpenDroid does. **Clear view** clears the display only.
- The bar at the bottom shows status and upload/download progress.
- **Quit OpenDroid** unmounts all volumes and stops the local server. Closing the browser tab is not enough; the app stays in the background until you click Quit.
- If you double-click `OpenDroid.app` again while the first copy is running, the same panel opens in the browser.

### Command line

Everything the panel does is also available in the terminal (run from the project folder):

```bash
python3 -m opendroid devices                        # list ADB and MTP devices
python3 -m opendroid mtp                            # list MTP devices and their storages
python3 -m opendroid ls <serial> /sdcard/DCIM       # list a folder on the phone
python3 -m opendroid pull <serial> /sdcard/DCIM/a.jpg ./a.jpg   # copy from phone to Mac
python3 -m opendroid push <serial> ./a.txt /sdcard/Download/a.txt  # copy from Mac to phone
python3 -m opendroid mount --serial <serial>        # mount until you press Ctrl-C
python3 -m opendroid mount --serial <serial> --rw --root /   # read-write, whole disk
python3 -m opendroid mount --mtp 0 --name "My Phone"         # mount over MTP
python3 -m opendroid mount --demo ~/Pictures --name Pictures # try it without a phone
python3 -m opendroid serve --serial <serial>        # WebDAV server only, no mount
python3 -m opendroid unmount ~/OpenDroid/Volumes/Pixel-7
python3 -m opendroid pair 192.168.1.50:37123 123456 # Wi-Fi pairing (Android 11+)
python3 -m opendroid connect 192.168.1.50:37099     # connect over Wi-Fi to a paired phone
python3 -m opendroid wifi <serial>                  # switch a USB phone to Wi-Fi (Android 10 and older)
python3 -m opendroid version
```

For the options of a command, run `python3 -m opendroid <command> --help`.

### Troubleshooting

| Problem | Fix |
| --- | --- |
| The phone is not in the sidebar | Unlock the phone, reconnect the cable and set the USB mode to File Transfer. For ADB, confirm "Allow USB debugging" on the phone. Then click **Refresh devices**. |
| MTP does not work or says "Get Storage information failed" | Another app (for example MacDroid) is using the phone. Only one app can use the phone's MTP connection at a time. Quit that app and click **Refresh devices** again. |
| Message "A volume is already mounted at …" | This phone is already mounted. Click **Unmount**, or quit the app and open it again. |
| Mounting in Finder fails | Check the **Activity log** tab and the file `~/Library/Logs/OpenDroid/app.log`. Make sure `~/OpenDroid/Volumes` is writable. If macOS asks for permission to access files and folders, allow it. |
| Download from the panel does not start | The browser blocked the download. Allow downloads for `127.0.0.1` in the browser, or copy the file from the mounted volume in Finder. |
| The Wi-Fi connection drops or does not work | The Mac and the phone must be on the same network. Try the address and port again (they may have changed), or pair again. |
| Opening the app again does not show the panel | Did you start the server from the terminal? Check the port. In normal use the first copy opens the same panel again; to start fresh, click **Quit OpenDroid** first. |
| A volume is left after the app closes suddenly | In the terminal run `diskutil unmount force ~/OpenDroid/Volumes/<phone name>`, then open the app again. |

### Privacy and security

- The panel server and the WebDAV server listen only on `127.0.0.1` (this Mac) and cannot be reached from outside.
- These servers accept requests only from the OpenDroid panel on this Mac, so other web pages cannot control OpenDroid through the browser.
- There is no account, no ads, no telemetry and no data upload.
- The app uses only ADB, MTP and standard WebDAV. It contains no code from MacDroid or any other commercial product.

### Uninstall and cleanup

1. Click **Quit OpenDroid** in the panel.
2. If a volume is still mounted, detach it with `diskutil unmount ~/OpenDroid/Volumes/<phone name>`.
3. Move `OpenDroid.app` to the Trash.
4. If you want, delete these folders: `~/OpenDroid`, `~/Library/Logs/OpenDroid` and `~/Library/Caches/OpenDroid`.

### Known limitations

- The control panel is a local web page in the browser (opened by `OpenDroid.app`), not a native AppKit window.
- ADB, real WebDAV mounting in Finder and file copying were tested and work. MTP with a real phone was not fully tested in the build environment because MacDroid was running and held the phone; MTP device discovery and opening the device handle were tested. If MTP does not work, quit MacDroid or use ADB.
- These MacDroid features are not in this release: a native File Provider driver and macFUSE, QR pairing, folder encryption, a menu bar icon, auto-mount at login, and AppleScript support.
- The app and the DMG are signed ad-hoc and not notarized. They open normally on this Mac; on another Mac, macOS warns about an unidentified developer the first time (right-click → Open). Removing that warning needs an Apple Developer account and notarization.
- Tested only on macOS arm64 with Python 3.9.

### License and third-party components

- OpenDroid is released under the **MIT** license; the full text is in `LICENSE`.
- `vendor/platform-tools/adb` is Android SDK Platform-Tools under the Apache 2.0 license.
- `vendor/mtplibs/libmtp.9.dylib` and `vendor/mtplibs/libusb-1.0.0.dylib` are under the LGPL-2.1-or-later license. Their license texts are in the same folder.
