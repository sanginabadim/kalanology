# فروشگاه آنلاین چند تأمین‌کننده — Generic Multi-Supplier E-Commerce

فروشگاه آنلاین فارسی، RTL، Mobile-first و قابل توسعه با Django.

## وضعیت پروژه

**Phase 0 — Foundation** ✅
زیرساخت اصلی پروژه ساخته شده است:

- Django 5.x — Python 3.11+ — SQLite (توسعه)
- Settings تقسیم‌شده: `base` / `development` / `production`
- متغیرهای محیطی با `django-environ` (`.env`)
- Custom User با شماره تلفن (`USERNAME_FIELD = "phone"`)
- Bootstrap 5.3 RTL + Bootstrap Icons + فونت Vazirmatn
- سیستم تم روشن/تیره/سیستم با ذخیره در `localStorage` و Anti-FOUC
- صفحات خطای 404 / 403 / 500
- Logging پایه و تست‌های خودکار

## ساختار پروژه

```text
config/          پروژه Django (settings/urls/asgi/wsgi)
apps/core        صفحات عمومی (Home + Error handlers)
apps/accounts    مدل کاربر سفارشی
templates/       قالب‌های عمومی
static/          CSS/JS تصاویر
media/           فایل‌های آپلودشده (در Git نیست)
```

## اجرای محلی

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py migrate
python manage.py runserver
```

## تست

```powershell
python manage.py check
python manage.py test
```

## محیط‌ها

| Environment | Settings Module |
|---|---|
| توسعه | `config.settings.development` (پیش‌فرض) |
| تولید | `config.settings.production` |

## نکته امنیتی

`.env` هرگز در Git commit نمی‌شود. برای Production مقدار واقعی
`DJANGO_SECRET_KEY` را از سرویس امن (مثل سیستم محیطی) بخوانید.