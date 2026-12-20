# پنل مدیریت «از درس»

مدیریت بسته‌های محتوا (اکسل ← JSON) و پیام‌های پاپ‌آپ اپ. Flask + openpyxl، بدون دیتابیس (فایل‌محور).

## راه‌اندازی
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# ساخت هش رمز
python -c "from werkzeug.security import generate_password_hash as g; import getpass; print(g(getpass.getpass()))"

export ADMIN_PASSWORD_HASH='...'      # خروجی بالا
export COOKIE_SECURE=1 TRUST_PROXY=1
gunicorn -w 2 -b 127.0.0.1:8000 app:app
```
برای تست محلی با http: `COOKIE_SECURE=0` و `flask --app app run`.

## استقرار (پیشنهادی)
- پشت **nginx با HTTPS** (برای ورود به پنل ضروری است).
- فایل‌های عمومی (`/pub/index.json`، `/pub/messages.json`، `/pub/packs/*.json`) را می‌توان مستقیم با nginx از `data/dist/` سرو کرد تا سریع‌تر باشد:
  ```nginx
  location /pub/ { alias /path/to/data/dist/; expires 1m; }
  location /     { proxy_pass http://127.0.0.1:8000; proxy_set_header Host $host;
                   proxy_set_header X-Forwarded-For $remote_addr; proxy_set_header X-Forwarded-Proto $scheme; }
  ```
- آدرس پنل را مخفی‌تر یا با IP/VPN محدود کنید.
- از پوشه `data/` (به‌خصوص `excel/` و `messages.json`) نسخه پشتیبان بگیرید؛ منبع اصلی همین‌هاست.

## کار با پنل
- **بسته‌ها:** فایل‌های اکسل (نام انگلیسی = شناسه بسته) را آپلود کنید. همه‌چیز اول اعتبارسنجی می‌شود؛ با یک خطا هیچ تغییری منتشر نمی‌شود. نسخه هر بسته با تغییر محتوا خودکار بالا می‌رود.
- **پیام‌ها:** عنوان، متن، دکمه (https)، پایه‌های هدف، بازه تاریخ و دفعات نمایش. با تغییر محتوا، پیام دوباره برای همه نمایش داده می‌شود.
- در `app/build.gradle.kts` اپ، `INDEX_URL` را `https://دامنه-شما/pub/index.json` بگذارید.

## امنیت (خلاصه)
رمز هش‌شده، سشن HttpOnly/SameSite، توکن CSRF روی همه فرم‌ها، محدودیت ۵ تلاش ورود در ۱۰ دقیقه، CSP سخت‌گیر، آپلود فقط .xlsx با نام امن، خروجی HTML اسکیپ‌شده، لاگ فعالیت‌ها.
