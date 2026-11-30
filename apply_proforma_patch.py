#!/usr/bin/env python3
"""
اعمال تغییرات پیش‌فاکتور روی فایل‌های موجود پروژه‌ی Fibonacci.

اجرا (از ریشه‌ی پروژه، کنار manage.py):
    python apply_proforma_patch.py

- همه‌ی تغییرات اول در حافظه ساخته و بررسی می‌شوند؛ اگر هر یک از نقطه‌های اتصال پیدا نشود
  (مثلاً فایل قبلاً تغییر کرده)، هیچ فایلی نوشته نمی‌شود و دلیلش چاپ می‌شود.
- پایان خط فایل‌ها (LF/CRLF) حفظ می‌شود.
- اجرای دوباره‌ی اسکریپت روی فایلی که قبلاً اصلاح شده، آن را رد می‌کند (تکراری اعمال نمی‌شود).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

NEW_INVOICE_MODELS = '''class Invoice(models.Model):
    """سربرگ فاکتور ورود/خروج. اقلام آن همان StockTransaction هایی هستند که invoice آن‌ها این فاکتور است.

    پیش‌فاکتور (status=pending) هنوز StockTransaction ندارد و موجودی را کم نمی‌کند؛ اقلامش در
    InvoiceItem نگه‌داری می‌شود و با «تایید» برای هر قلم یک تراکنش خروج ساخته می‌شود.
    فاکتورهای معمولی ورود/خروج از ابتدا confirmed هستند.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "پیش‌فاکتور (تایید نشده)"
        CONFIRMED = "confirmed", "تایید شده"
        CANCELLED = "cancelled", "لغو شده"

    code = models.CharField("شماره فاکتور", max_length=30, unique=True)
    type = models.CharField("نوع", max_length=3, choices=StockTransaction.Type.choices)
    warehouse = models.ForeignKey(
        Warehouse, verbose_name="انبار", on_delete=models.PROTECT, related_name="invoices"
    )
    buyer_name = models.CharField("نام خریدار", max_length=120, blank=True)
    buyer_phone = models.CharField("شماره موبایل خریدار", max_length=20, blank=True, db_index=True)
    note = models.CharField("توضیحات", max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="ثبت‌کننده",
        on_delete=models.SET_NULL, null=True, blank=True, related_name="invoices",
    )
    created_at = models.DateTimeField("تاریخ", auto_now_add=True, db_index=True)
    status = models.CharField(
        "وضعیت", max_length=10, choices=Status.choices, default=Status.CONFIRMED, db_index=True,
    )
    confirmed_at = models.DateTimeField("تاریخ تایید", null=True, blank=True)
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="تایید‌کننده",
        on_delete=models.SET_NULL, null=True, blank=True, related_name="confirmed_invoices",
    )

    class Meta:
        verbose_name = "فاکتور"
        verbose_name_plural = "فاکتورها"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.code} ({self.get_type_display()})"


class InvoiceItem(models.Model):
    """قلم پیش‌فاکتور. موجودی را تغییر نمی‌دهد؛ فقط تا لحظه‌ی تایید نگه‌داری می‌شود."""

    invoice = models.ForeignKey(
        Invoice, verbose_name="فاکتور", on_delete=models.CASCADE, related_name="items"
    )
    variant = models.ForeignKey(
        ProductVariant, verbose_name="کالا (رنگ/سایز)", on_delete=models.CASCADE, related_name="invoice_items"
    )
    quantity = models.PositiveIntegerField("تعداد", validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(
        "قیمت واحد", max_digits=14, decimal_places=0, null=True, blank=True, validators=[MinValueValidator(0)],
    )

    class Meta:
        verbose_name = "قلم فاکتور"
        verbose_name_plural = "اقلام فاکتور"
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(fields=["invoice", "variant"], name="unique_invoice_item_variant"),
        ]

    def __str__(self):
        return f"{self.quantity} × {self.variant}"


'''

NAV_LINK = '''<a href="{% url 'application:proforma_list' %}" class="{% if section == 'proforma' %}active{% endif %}" {% if section == 'proforma' %}aria-current="page"{% endif %}>
        <svg viewBox="0 0 24 24"><path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z"/><path d="M14 3v5h5"/><path d="M9 13h6"/><path d="M9 17h4"/></svg>
        پیش‌فاکتور
      </a>
      '''


def once(text, old, new, label):
    n = text.count(old)
    if n != 1:
        raise SystemExit(f"[خطا] {label}: متن مورد انتظار {n} بار پیدا شد (باید دقیقاً ۱ بار باشد).")
    return text.replace(old, new)


def patch_models(t):
    t = once(
        t, '        USER_MANAGE = "user_manage", "مدیریت کاربران"\n',
        '        USER_MANAGE = "user_manage", "مدیریت کاربران"\n'
        '        PROFORMA_CREATE = "proforma_create", "ثبت پیش‌فاکتور"\n'
        '        PROFORMA_CONFIRM = "proforma_confirm", "تایید پیش‌فاکتور"\n'
        '        PROFORMA_CANCEL = "proforma_cancel", "لغو پیش‌فاکتور"\n',
        "models.py / ActivityLog.Action",
    )
    start = t.find("class Invoice(models.Model):")
    end = t.find("class ActivityLog(models.Model):")
    if start == -1 or end == -1 or end < start or t.count("class Invoice(models.Model):") != 1:
        raise SystemExit("[خطا] models.py: کلاس Invoice یا ActivityLog پیدا نشد.")
    return t[:start] + NEW_INVOICE_MODELS + t[end:]


def patch_urls(t):
    t = once(
        t, "from . import reports, settings_pages, views, warehouses, woo_pages , invoice , categories , exports",
        "from . import reports, settings_pages, views, warehouses, woo_pages , invoice , categories , exports, proforma",
        "urls.py / import",
    )
    return once(
        t, '    path("api/invoice/submit/", invoice.invoice_submit, name="api_invoice_submit"),\n',
        '    path("api/invoice/submit/", invoice.invoice_submit, name="api_invoice_submit"),\n'
        '    path("proforma/", proforma.proforma_list, name="proforma_list"),\n'
        '    path("proforma/new/", proforma.proforma_page, name="proforma_new"),\n'
        '    path("proforma/<int:pk>/", proforma.proforma_detail, name="proforma_detail"),\n'
        '    path("proforma/<int:pk>/confirm/", proforma.proforma_confirm, name="proforma_confirm"),\n'
        '    path("proforma/<int:pk>/cancel/", proforma.proforma_cancel, name="proforma_cancel"),\n'
        '    path("api/proforma/submit/", proforma.proforma_submit, name="api_proforma_submit"),\n',
        "urls.py / routes",
    )


def patch_nav_tags(t):
    return once(
        t, '    "reports": "reports", "invoice_detail": "reports",\n',
        '    "reports": "reports", "invoice_detail": "reports",\n'
        '    "proforma_list": "proforma", "proforma_new": "proforma", "proforma_detail": "proforma",\n',
        "nav_tags.py",
    )


def patch_invoice(t):
    t = once(
        t, "from django.shortcuts import get_object_or_404, render\n",
        "from django.shortcuts import get_object_or_404, redirect, render\n", "invoice.py / import",
    )
    return once(
        t, "    rows = []\n",
        "    if invoice.status != Invoice.Status.CONFIRMED:\n"
        "        # پیش‌فاکتور تاییدنشده/لغوشده صفحه‌ی خودش را دارد\n"
        '        return redirect("application:proforma_detail", pk=invoice.pk)\n'
        "    rows = []\n",
        "invoice.py / invoice_detail",
    )


def patch_reports(t):
    return once(
        t, "    base = Invoice.objects.all()\n",
        "    # پیش‌فاکتورهای تاییدنشده/لغوشده جزو فاکتورها نیستند (فهرستشان در بخش «پیش‌فاکتور» است)\n"
        "    base = Invoice.objects.filter(status=Invoice.Status.CONFIRMED)\n",
        "reports.py",
    )


def patch_home_base(t):
    anchor = ("<a href=\"{% url 'application:stock_in' %}\" class=\"{% if section == 'stock_in' %}active{% endif %}\" "
              "{% if section == 'stock_in' %}aria-current=\"page\"{% endif %}>")
    return once(t, anchor, NAV_LINK + anchor, "home-base.html / منو")


def patch_stock_invoice(t):
    t = once(
        t, "{% block title %}{% if is_out %}فاکتور خروج{% else %}فاکتور ورود{% endif %} | سامانه انبارداری{% endblock %}",
        "{% block title %}{% if is_proforma %}پیش‌فاکتور{% elif is_out %}فاکتور خروج{% else %}فاکتور ورود{% endif %} | سامانه انبارداری{% endblock %}",
        "stock_invoice / title",
    )
    t = once(
        t, "{% block page_title %}{% if is_out %}فاکتور خروج از انبار{% else %}فاکتور ورود به انبار{% endif %}{% endblock %}",
        "{% block page_title %}{% if is_proforma %}پیش‌فاکتور فروش{% elif is_out %}فاکتور خروج از انبار{% else %}فاکتور ورود به انبار{% endif %}{% endblock %}",
        "stock_invoice / page_title",
    )
    t = once(
        t, "{% block page_subtitle %}کالاها را با بارکدخوان، کد کالا یا نام جستجو کنید و همه را یک‌جا ثبت کنید{% endblock %}",
        "{% block page_subtitle %}{% if is_proforma %}پیش‌فاکتور موجودی انبار را کم نمی‌کند؛ بعد از تایید به فاکتور خروج تبدیل می‌شود"
        "{% else %}کالاها را با بارکدخوان، کد کالا یا نام جستجو کنید و همه را یک‌جا ثبت کنید{% endif %}{% endblock %}",
        "stock_invoice / page_subtitle",
    )
    t = once(
        t, "     data-submit-url=\"{% url 'application:api_invoice_submit' %}\"\n",
        "     data-submit-url=\"{% if is_proforma %}{% url 'application:api_proforma_submit' %}{% else %}{% url 'application:api_invoice_submit' %}{% endif %}\"\n"
        "     data-proforma=\"{% if is_proforma %}1{% endif %}\"\n",
        "stock_invoice / data-submit-url",
    )
    t = once(
        t, "<h2>{% if is_out %}مشخصات خروج{% else %}مشخصات ورود{% endif %}</h2>",
        "<h2>{% if is_proforma %}مشخصات پیش‌فاکتور{% elif is_out %}مشخصات خروج{% else %}مشخصات ورود{% endif %}</h2>",
        "stock_invoice / aside title",
    )
    t = once(
        t, "{% if is_out %}ثبت خروج از انبار{% else %}ثبت ورود به انبار{% endif %}",
        "{% if is_proforma %}ثبت پیش‌فاکتور{% elif is_out %}ثبت خروج از انبار{% else %}ثبت ورود به انبار{% endif %}",
        "stock_invoice / submit button",
    )
    t = once(
        t, "id=\"mSubmit\" disabled>{% if is_out %}ثبت خروج{% else %}ثبت ورود{% endif %}</button>",
        "id=\"mSubmit\" disabled>{% if is_proforma %}ثبت پیش‌فاکتور{% elif is_out %}ثبت خروج{% else %}ثبت ورود{% endif %}</button>",
        "stock_invoice / mobile button",
    )
    t = once(
        t, "<h2>✔ {% if is_out %}خروج{% else %}ورود{% endif %} با موفقیت ثبت شد</h2>",
        "<h2>✔ {% if is_proforma %}پیش‌فاکتور{% elif is_out %}خروج{% else %}ورود{% endif %} با موفقیت ثبت شد</h2>",
        "stock_invoice / done title",
    )
    t = once(
        t, "<a class=\"btn-sm ghost\" href=\"{% url 'application:report_transactions' %}\" style=\"display:inline-flex;align-items:center\">گزارش تراکنش‌ها</a>",
        "{% if is_proforma %}<a class=\"btn-sm ghost\" href=\"{% url 'application:proforma_list' %}\" style=\"display:inline-flex;align-items:center\">فهرست پیش‌فاکتورها</a>"
        "{% else %}<a class=\"btn-sm ghost\" href=\"{% url 'application:report_transactions' %}\" style=\"display:inline-flex;align-items:center\">گزارش تراکنش‌ها</a>{% endif %}",
        "stock_invoice / done link",
    )
    t = once(
        t, "  var IS_OUT = root.getAttribute('data-movement') === 'out';\n",
        "  var IS_OUT = root.getAttribute('data-movement') === 'out';\n"
        "  var IS_PRE = root.getAttribute('data-proforma') === '1';   // پیش‌فاکتور: موجودی کم نمی‌شود\n",
        "stock_invoice / IS_PRE",
    )
    t = once(
        t, "submitBtn.textContent = b ? 'در حال ثبت...' : (IS_OUT ? 'ثبت خروج از انبار' : 'ثبت ورود به انبار');",
        "submitBtn.textContent = b ? 'در حال ثبت...' : (IS_PRE ? 'ثبت پیش‌فاکتور' : (IS_OUT ? 'ثبت خروج از انبار' : 'ثبت ورود به انبار'));",
        "stock_invoice / setBusy 1",
    )
    t = once(
        t, "mSubmit.textContent = b ? '...' : (IS_OUT ? 'ثبت خروج' : 'ثبت ورود');",
        "mSubmit.textContent = b ? '...' : (IS_PRE ? 'ثبت پیش‌فاکتور' : (IS_OUT ? 'ثبت خروج' : 'ثبت ورود'));",
        "stock_invoice / setBusy 2",
    )
    t = once(
        t, "ps.appendChild(el('h1', null, (d.type === 'out' ? 'فاکتور خروج از انبار' : 'فاکتور ورود به انبار')));",
        "ps.appendChild(el('h1', null, (d.proforma ? 'پیش‌فاکتور فروش' : (d.type === 'out' ? 'فاکتور خروج از انبار' : 'فاکتور ورود به انبار'))));",
        "stock_invoice / print title",
    )
    t = once(
        t, "    meta.appendChild(el('span', null, 'انبار: ' + d.warehouse));\n",
        "    meta.appendChild(el('span', null, 'انبار: ' + d.warehouse));\n"
        "    if (d.proforma) meta.appendChild(el('span', null, 'وضعیت: تایید نشده — موجودی انبار کسر نشده است'));\n",
        "stock_invoice / print meta",
    )
    return t


PATCHES = [
    ("application/models.py", patch_models, "class InvoiceItem(models.Model):"),
    ("application/urls.py", patch_urls, "api_proforma_submit"),
    ("application/templatetags/nav_tags.py", patch_nav_tags, '"proforma_list"'),
    ("application/invoice.py", patch_invoice, "proforma_detail"),
    ("application/reports.py", patch_reports, "status=Invoice.Status.CONFIRMED"),
    ("templates/home-base.html", patch_home_base, "application:proforma_list"),
    ("templates/stock_invoice.html", patch_stock_invoice, "IS_PRE"),
]


def main():
    results = []
    for rel, func, marker in PATCHES:
        path = ROOT / rel
        if not path.exists():
            raise SystemExit(f"[خطا] فایل پیدا نشد: {rel} (اسکریپت را از ریشه‌ی پروژه اجرا کنید)")
        raw = path.read_bytes().decode("utf-8")
        crlf = "\r\n" in raw
        text = raw.replace("\r\n", "\n")
        if marker in text:
            print(f"[رد شد] {rel}: قبلاً اصلاح شده است.")
            continue
        new = func(text)
        if crlf:
            new = new.replace("\n", "\r\n")
        results.append((path, new, rel))

    for path, new, rel in results:
        path.write_bytes(new.encode("utf-8"))
        print(f"[اعمال شد] {rel}")
    print("تمام. حالا:  python manage.py migrate  و  python manage.py test application")


if __name__ == "__main__":
    sys.exit(main())
