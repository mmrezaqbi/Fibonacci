"""
پیش‌فاکتور فروش: فاکتوری که تا زمان «تایید» موجودی انبار را کم نمی‌کند.

چرخه‌ی کار:
  ثبت پیش‌فاکتور  ->  Invoice(status=pending) + اقلام در InvoiceItem   (موجودی دست نمی‌خورد)
  تایید           ->  برای هر قلم یک StockTransaction «خروج» ساخته می‌شود (همان منطق کسر موجودی
                      و اعتبارسنجی موجودی در StockTransaction.save) و status=confirmed می‌شود
  لغو             ->  status=cancelled (چون چیزی از انبار کم نشده، چیزی برنمی‌گردد)

بعد از تایید، فاکتور مثل هر فاکتور خروج دیگری در «گزارش فاکتورها» و «گزارش فروش» دیده می‌شود.
تا آن موقع فقط در همین بخش (فهرست پیش‌فاکتورها) است و در گزارش‌های مالی/انبار اثری ندارد.

ویوها:
  proforma_list     -> فهرست پیش‌فاکتورها (پیش‌فرض: تایید نشده‌ها)
  proforma_page     -> صفحه‌ی ثبت پیش‌فاکتور (همان قالب فاکتور خروج با چند تفاوت)
  proforma_submit   -> API ثبت پیش‌فاکتور
  proforma_detail   -> نمایش/چاپ پیش‌فاکتور + دکمه‌های تایید و لغو
  proforma_confirm  -> تایید (کسر از انبار)
  proforma_cancel   -> لغو

سطح دسترسی: ثبت، تایید و لغو فقط «انباردار» و «مدیر»؛ «مشاهده‌گر» فقط می‌تواند ببیند.
"""
import json
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import (
    Count, DecimalField, Exists, ExpressionWrapper, F, IntegerField, OuterRef, Q, Sum, Value,
)
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from .activity import A, log_activity
from .invoice import MAX_LINES, MAX_PRICE, MAX_QTY, _fail, _fit_note
from .invoice_utils import BUYER_NAME_MAX, clean_buyer_name, invoice_search_q, is_valid_mobile, normalize_phone
from .models import Invoice, InvoiceItem, ProductVariant, StockTransaction, StoreSettings, Warehouse
from .permissions import has_role, role_required
from .reports import _jalali_stamp, _paginate

PROFORMA_PAGE_SIZE = 25
_MONEY = DecimalField(max_digits=20, decimal_places=0)
STATUS_FILTERS = ("pending", "confirmed", "cancelled", "all")


def _proformas():
    """همه‌ی فاکتورهایی که از مسیر پیش‌فاکتور ساخته شده‌اند (هر کدام اقلام InvoiceItem دارد)."""
    return Invoice.objects.filter(Exists(InvoiceItem.objects.filter(invoice_id=OuterRef("pk"))))


def _line_amount(prefix="items__"):
    return ExpressionWrapper(
        F(f"{prefix}quantity") * Coalesce(f"{prefix}unit_price", Value(0), output_field=_MONEY),
        output_field=_MONEY,
    )


# ---------------------------------------------------------------------------
# فهرست
# ---------------------------------------------------------------------------
@login_required
def proforma_list(request):
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "pending").strip()
    if status not in STATUS_FILTERS:
        status = "pending"

    base = _proformas()
    if q:
        base = base.filter(invoice_search_q(q))

    counts = base.aggregate(
        pending=Count("pk", filter=Q(status=Invoice.Status.PENDING)),
        confirmed=Count("pk", filter=Q(status=Invoice.Status.CONFIRMED)),
        cancelled=Count("pk", filter=Q(status=Invoice.Status.CANCELLED)),
    )
    pending_amount = InvoiceItem.objects.filter(
        invoice__in=base.filter(status=Invoice.Status.PENDING).values("pk"),
    ).aggregate(total=Sum(_line_amount("")))["total"] or 0

    shown = base if status == "all" else base.filter(status=status)
    qs = (
        shown.select_related("warehouse", "created_by")
        .annotate(
            n_lines=Count("items"),
            qty_sum=Coalesce(Sum("items__quantity"), Value(0), output_field=IntegerField()),
            amount=Coalesce(Sum(_line_amount()), Value(0), output_field=_MONEY),
        )
        .order_by("-created_at", "-pk")
    )

    context = _paginate(request, qs, PROFORMA_PAGE_SIZE)
    context.update({
        "summary": {**counts, "pending_amount": pending_amount},
        "filters": {"q": q, "status": status},
        "has_filters": bool(q) or status != "pending",
        "can_create": has_role(request.user, "keeper"),
    })
    return render(request, "proforma_list.html", context)


# ---------------------------------------------------------------------------
# ثبت پیش‌فاکتور
# ---------------------------------------------------------------------------
@role_required("keeper")
def proforma_page(request):
    """همان صفحه‌ی فاکتور خروج (stock_invoice.html) با is_proforma=True."""
    warehouses = list(Warehouse.objects.filter(is_active=True))
    return render(request, "stock_invoice.html", {
        "movement": "out",
        "is_out": True,
        "is_proforma": True,
        "warehouses": warehouses,
        "default_warehouse": warehouses[0].pk if len(warehouses) == 1 else "",
    })


@role_required("keeper")
@require_POST
def proforma_submit(request):
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _fail("درخواست نامعتبر است.")
    if not isinstance(payload, dict):
        return _fail("درخواست نامعتبر است.")

    try:
        warehouse = Warehouse.objects.get(pk=int(payload.get("warehouse")), is_active=True)
    except (TypeError, ValueError, Warehouse.DoesNotExist):
        return _fail("انبار را انتخاب کنید.")

    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return _fail("پیش‌فاکتور خالی است.")
    if len(raw_items) > MAX_LINES:
        return _fail(f"حداکثر {MAX_LINES} قلم در هر پیش‌فاکتور مجاز است.")

    # ادغام ردیف‌های تکراریِ یک کالا (تعدادها جمع می‌شوند؛ قیمت آخرین ردیف می‌ماند)
    wanted, prices = {}, {}
    for item in raw_items:
        try:
            vid = int(item.get("variant"))
            qty = int(item.get("quantity"))
        except (AttributeError, TypeError, ValueError):
            return _fail("اطلاعات یکی از اقلام نامعتبر است.")
        if qty < 1 or qty > MAX_QTY:
            return _fail("تعداد هر قلم باید عددی مثبت (حداکثر %d) باشد." % MAX_QTY)

        raw_price = item.get("price")
        try:
            price = None if raw_price in (None, "") else int(raw_price)
        except (TypeError, ValueError):
            return _fail("قیمت یکی از اقلام نامعتبر است.")
        if price is None:
            return _fail("قیمت واحد هر قلم را وارد کنید.")
        if not (0 <= price <= MAX_PRICE):
            return _fail("قیمت هر قلم باید بین ۰ و %d باشد." % MAX_PRICE)

        wanted[vid] = wanted.get(vid, 0) + qty
        prices[vid] = price

    buyer_name = clean_buyer_name(payload.get("buyer_name"))
    buyer_phone = normalize_phone(payload.get("buyer_phone"))
    if not buyer_name:
        return _fail("نام خریدار را وارد کنید.")
    if len(buyer_name) > BUYER_NAME_MAX:
        return _fail("نام خریدار حداکثر %d حرف می‌تواند باشد." % BUYER_NAME_MAX)
    if not is_valid_mobile(buyer_phone):
        return _fail("شماره موبایل خریدار نامعتبر است (مثال: 09123456789).")

    # موجودی در این مرحله بررسی یا رزرو نمی‌شود؛ فقط وجود و فعال بودن کالا.
    found = set(
        ProductVariant.objects.filter(pk__in=wanted, is_active=True, product__is_active=True)
        .values_list("pk", flat=True)
    )
    missing = [vid for vid in sorted(wanted) if vid not in found]
    if missing:
        return _fail(
            "پیش‌فاکتور ثبت نشد؛ اقلام مشخص‌شده را اصلاح کنید.", status=409,
            errors=[{"variant": vid, "message": "این کالا پیدا نشد یا غیرفعال است."} for vid in missing],
        )

    code = f"P{timezone.localtime():%y%m%d}-{uuid.uuid4().hex[:5].upper()}"
    user_note = str(payload.get("note") or "").strip()
    with transaction.atomic():
        invoice = Invoice.objects.create(
            code=code, type=StockTransaction.Type.OUT, status=Invoice.Status.PENDING,
            warehouse=warehouse, buyer_name=buyer_name, buyer_phone=buyer_phone,
            note=user_note[:Invoice._meta.get_field("note").max_length],
            created_by=request.user,
        )
        InvoiceItem.objects.bulk_create([
            InvoiceItem(invoice=invoice, variant_id=vid, quantity=wanted[vid], unit_price=prices[vid])
            for vid in sorted(wanted)
        ])

    total_qty = sum(wanted.values())
    log_activity(
        request, A.PROFORMA_CREATE,
        f"پیش‌فاکتور {code} — {len(wanted)} قلم، {total_qty} عدد، انبار {warehouse.name}، خریدار: {buyer_name}",
    )
    return JsonResponse({
        "ok": True,
        "proforma": True,
        "code": code,
        "type": "out",
        "lines": len(wanted),
        "quantity": total_qty,
        "total": sum(wanted[vid] * prices[vid] for vid in wanted),
        "warehouse": warehouse.name,
        "store_name": StoreSettings.load().store_name,
        "buyer_name": buyer_name,
        "buyer_phone": buyer_phone,
        "date": _jalali_stamp(invoice.created_at),
    })


# ---------------------------------------------------------------------------
# نمایش / چاپ
# ---------------------------------------------------------------------------
@login_required
def proforma_detail(request, pk):
    invoice = get_object_or_404(
        Invoice.objects.select_related("warehouse", "created_by", "confirmed_by"), pk=pk
    )
    if invoice.status == Invoice.Status.CONFIRMED:
        # بعد از تایید، سند نهایی همان صفحه‌ی فاکتور خروج است
        return redirect("application:invoice_detail", pk=invoice.pk)

    rows = []
    total_qty = total_amount = 0
    any_short = False
    items = (
        invoice.items
        .select_related("variant__product", "variant__color", "variant__size")
        .order_by("variant__product__name", "variant__color__name", "variant__size__sort_order", "pk")
    )
    for it in items:
        line_total = it.quantity * (it.unit_price or 0)
        short = it.quantity > it.variant.stock
        any_short = any_short or short
        total_qty += it.quantity
        total_amount += line_total
        rows.append({"item": it, "line_total": line_total, "stock": it.variant.stock, "short": short})

    pending = invoice.status == Invoice.Status.PENDING
    return render(request, "proforma_detail.html", {
        "invoice": invoice,
        "rows": rows,
        "total_qty": total_qty,
        "total_amount": total_amount,
        "any_short": any_short and pending,
        "is_pending": pending,
        "can_act": pending and has_role(request.user, "keeper"),
        "store_name": StoreSettings.load().store_name,
    })


# ---------------------------------------------------------------------------
# تایید
# ---------------------------------------------------------------------------
class ConfirmError(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.message = message
        self.details = details or []


def confirm_invoice(invoice_id, user):
    """
    پیش‌فاکتور را تایید و موجودی را کم می‌کند؛ یا همه‌چیز انجام می‌شود، یا هیچ‌چیز.
    قفل ردیف فاکتور از تایید هم‌زمان (دو بار کسر) جلوگیری می‌کند و قفل ردیف کالاها
    (به ترتیب شناسه) از deadlock با فاکتورهای هم‌زمان.
    """
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice_id)
        if invoice.status != Invoice.Status.PENDING:
            raise ConfirmError("این پیش‌فاکتور قبلاً تایید یا لغو شده و دوباره قابل تایید نیست.")
        if not invoice.warehouse.is_active:
            raise ConfirmError("انبار این پیش‌فاکتور غیرفعال شده است.")

        items = list(
            invoice.items.select_related("variant__product", "variant__color", "variant__size")
            .order_by("variant_id")
        )
        if not items:
            raise ConfirmError("این پیش‌فاکتور قلمی ندارد.")

        locked = {
            v.pk: v for v in
            ProductVariant.objects.select_for_update()
            .filter(pk__in=[it.variant_id for it in items]).order_by("pk")
        }
        problems = []
        for it in items:
            v = locked.get(it.variant_id)
            if v is None or not v.is_active:
                problems.append(f"«{it.variant}» پیدا نشد یا غیرفعال است.")
            elif v.stock < it.quantity:
                problems.append(f"«{it.variant}»: موجودی فعلی {v.stock} است ولی {it.quantity} عدد لازم است.")
        if problems:
            raise ConfirmError("موجودی کافی نیست؛ پیش‌فاکتور تایید نشد و چیزی از انبار کم نشد.", problems)

        note = _fit_note(f"فاکتور خروج {invoice.code}" + (f" — {invoice.note}" if invoice.note else ""))
        for it in items:
            StockTransaction(
                variant=locked[it.variant_id], warehouse=invoice.warehouse,
                type=StockTransaction.Type.OUT, quantity=it.quantity, unit_price=it.unit_price,
                note=note, created_by=user, invoice=invoice,
            ).save()

        invoice.status = Invoice.Status.CONFIRMED
        invoice.confirmed_at = timezone.now()
        invoice.confirmed_by = user
        invoice.save(update_fields=["status", "confirmed_at", "confirmed_by"])
    return invoice


@role_required("keeper")
@require_POST
def proforma_confirm(request, pk):
    get_object_or_404(Invoice, pk=pk)
    try:
        invoice = confirm_invoice(pk, request.user)
    except ConfirmError as exc:
        messages.error(request, exc.message)
        for detail in exc.details[:10]:
            messages.warning(request, detail)
        return redirect("application:proforma_detail", pk=pk)
    except ValidationError as exc:
        # مثلاً موجودی هم‌زمان توسط کاربر دیگری کم شده است
        messages.error(request, " ".join(exc.messages) or "تایید پیش‌فاکتور انجام نشد.")
        return redirect("application:proforma_detail", pk=pk)

    count = invoice.transactions.count()
    qty = invoice.transactions.aggregate(s=Sum("quantity"))["s"] or 0
    log_activity(
        request, A.PROFORMA_CONFIRM,
        f"تایید پیش‌فاکتور {invoice.code} — {count} قلم، {qty} عدد، انبار {invoice.warehouse.name}",
    )
    messages.success(request, f"پیش‌فاکتور {invoice.code} تایید شد و موجودی انبار کم شد.")
    return redirect("application:invoice_detail", pk=invoice.pk)


# ---------------------------------------------------------------------------
# لغو
# ---------------------------------------------------------------------------
@role_required("keeper")
@require_POST
def proforma_cancel(request, pk):
    with transaction.atomic():
        invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk)
        if invoice.status != Invoice.Status.PENDING:
            messages.error(request, "فقط پیش‌فاکتورِ تاییدنشده قابل لغو است.")
            return redirect("application:proforma_detail", pk=pk)
        invoice.status = Invoice.Status.CANCELLED
        invoice.save(update_fields=["status"])

    log_activity(request, A.PROFORMA_CANCEL, f"لغو پیش‌فاکتور {invoice.code}")
    messages.success(request, f"پیش‌فاکتور {invoice.code} لغو شد. موجودی انبار تغییری نکرده بود.")
    return redirect("application:proforma_detail", pk=pk)
