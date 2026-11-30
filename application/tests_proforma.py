import json

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import ActivityLog, Color, Invoice, InvoiceItem, Product, ProductVariant, Size, StockTransaction, Warehouse
from .templatetags.nav_tags import section_for

User = get_user_model()


class ProformaNavTests(SimpleTestCase):
    def test_proforma_pages_keep_their_menu_item_active(self):
        for name in ("proforma_list", "proforma_new", "proforma_detail"):
            self.assertEqual(section_for(name), "proforma", name)


class ProformaFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user("admin", password="pw", is_superuser=True, is_staff=True)
        cls.warehouse = Warehouse.objects.create(name="مرکزی")
        color = Color.objects.create(name="مشکی", code="BLK")
        size = Size.objects.create(name="M", sort_order=1)
        product = Product.objects.create(name="پیراهن", sku="SH1", price=100000)
        cls.variant = ProductVariant.objects.create(product=product, color=color, size=size)
        StockTransaction(variant=cls.variant, warehouse=cls.warehouse,
                         type=StockTransaction.Type.IN, quantity=10).save()

    def setUp(self):
        self.client.force_login(self.admin)

    def _create(self, qty=3, price=150000, **extra):
        payload = {
            "type": "out", "warehouse": self.warehouse.pk, "note": "",
            "buyer_name": "علی رضایی", "buyer_phone": "09121111111",
            "items": [{"variant": self.variant.pk, "quantity": qty, "price": price}],
        }
        payload.update(extra)
        return self.client.post(
            reverse("application:api_proforma_submit"), json.dumps(payload), content_type="application/json",
        )

    def _stock(self):
        self.variant.refresh_from_db()
        return self.variant.stock

    def _new(self, **kw):
        res = self._create(**kw)
        self.assertEqual(res.status_code, 200, res.content)
        return Invoice.objects.get(code=res.json()["code"])

    # ---- ثبت ----
    def test_creating_proforma_does_not_touch_stock(self):
        res = self._create(qty=3)
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        self.assertTrue(data["proforma"])
        self.assertTrue(data["code"].startswith("P"))
        self.assertEqual(data["total"], 450000)

        invoice = Invoice.objects.get(code=data["code"])
        self.assertEqual(invoice.status, Invoice.Status.PENDING)
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.transactions.count(), 0)
        self.assertEqual(self._stock(), 10)
        self.assertTrue(ActivityLog.objects.filter(action="proforma_create").exists())

    def test_proforma_requires_buyer_and_price(self):
        self.assertEqual(self._create(buyer_name="").status_code, 400)
        self.assertEqual(self._create(buyer_phone="123").status_code, 400)
        self.assertEqual(self._create(price=None).status_code, 400)
        self.assertFalse(Invoice.objects.exists())

    # ---- تایید ----
    def test_confirm_deducts_stock_once(self):
        invoice = self._new(qty=3)
        url = reverse("application:proforma_confirm", args=[invoice.pk])
        res = self.client.post(url)
        self.assertRedirects(res, reverse("application:invoice_detail", args=[invoice.pk]))

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.CONFIRMED)
        self.assertEqual(invoice.confirmed_by, self.admin)
        self.assertIsNotNone(invoice.confirmed_at)
        self.assertEqual(self._stock(), 7)
        tx = invoice.transactions.get()
        self.assertEqual((tx.type, tx.quantity, int(tx.unit_price)), ("out", 3, 150000))

        self.client.post(url)  # تایید دوباره نباید دوباره کم کند
        self.assertEqual(self._stock(), 7)
        self.assertEqual(invoice.transactions.count(), 1)

    def test_confirm_is_blocked_when_stock_is_short(self):
        invoice = self._new(qty=8)
        # بعد از ثبت پیش‌فاکتور، فروش دیگری موجودی را پایین می‌آورد
        StockTransaction(variant=self.variant, warehouse=self.warehouse,
                         type=StockTransaction.Type.OUT, quantity=5).save()
        self.assertEqual(self._stock(), 5)

        res = self.client.post(reverse("application:proforma_confirm", args=[invoice.pk]))
        self.assertRedirects(res, reverse("application:proforma_detail", args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.PENDING)
        self.assertEqual(invoice.transactions.count(), 0)
        self.assertEqual(self._stock(), 5)

    # ---- لغو ----
    def test_cancel_keeps_stock_and_blocks_confirm(self):
        invoice = self._new(qty=3)
        self.client.post(reverse("application:proforma_cancel", args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.CANCELLED)
        self.assertEqual(self._stock(), 10)

        self.client.post(reverse("application:proforma_confirm", args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.CANCELLED)
        self.assertEqual(self._stock(), 10)

    # ---- گزارش‌ها ----
    def test_pending_is_hidden_from_reports_until_confirmed(self):
        invoice = self._new(qty=3)
        report_url = reverse("application:report_invoices")
        sales_url = reverse("application:report_sales")

        self.assertEqual(self.client.get(report_url).context["total_count"], 0)
        self.assertEqual(self.client.get(sales_url).context["summary"]["qty"], 0)

        self.client.post(reverse("application:proforma_confirm", args=[invoice.pk]))
        self.assertEqual(self.client.get(report_url).context["total_count"], 1)
        summary = self.client.get(sales_url).context["summary"]
        self.assertEqual((summary["qty"], summary["amount"], summary["invoices"]), (3, 450000, 1))

    def test_list_filters_by_status(self):
        pending = self._new(qty=1)
        done = self._new(qty=1)
        self.client.post(reverse("application:proforma_confirm", args=[done.pk]))
        url = reverse("application:proforma_list")

        def codes(**params):
            res = self.client.get(url, params)
            self.assertEqual(res.status_code, 200)
            return {inv.code for inv in res.context["page_obj"]}

        self.assertEqual(codes(), {pending.code})                       # پیش‌فرض: تایید نشده‌ها
        self.assertEqual(codes(status="confirmed"), {done.code})
        self.assertEqual(codes(status="all"), {pending.code, done.code})
        self.assertEqual(codes(q="09121111111"), {pending.code})

    # ---- صفحه‌ها و دسترسی ----
    def test_detail_pages_redirect_by_status(self):
        invoice = self._new(qty=2)
        self.assertEqual(self.client.get(reverse("application:proforma_detail", args=[invoice.pk])).status_code, 200)
        self.assertRedirects(
            self.client.get(reverse("application:invoice_detail", args=[invoice.pk])),
            reverse("application:proforma_detail", args=[invoice.pk]),
        )
        self.client.post(reverse("application:proforma_confirm", args=[invoice.pk]))
        self.assertRedirects(
            self.client.get(reverse("application:proforma_detail", args=[invoice.pk])),
            reverse("application:invoice_detail", args=[invoice.pk]),
        )

    def test_new_proforma_page_renders(self):
        res = self.client.get(reverse("application:proforma_new"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "پیش‌فاکتور")
        self.assertContains(res, reverse("application:api_proforma_submit"))

    def test_viewer_can_see_but_not_create_or_confirm(self):
        invoice = self._new(qty=2)
        viewer = User.objects.create_user("viewer", password="pw")
        self.client.force_login(viewer)

        self.assertEqual(self.client.get(reverse("application:proforma_list")).status_code, 200)
        self.assertEqual(self.client.get(reverse("application:proforma_detail", args=[invoice.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("application:proforma_new")).status_code, 302)
        self.assertEqual(self._create().status_code, 302)
        self.client.post(reverse("application:proforma_confirm", args=[invoice.pk]))
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.PENDING)
        self.assertEqual(self._stock(), 10)

    def test_regular_invoices_are_still_confirmed_and_have_no_items(self):
        res = self.client.post(
            reverse("application:api_invoice_submit"),
            json.dumps({"type": "out", "warehouse": self.warehouse.pk, "buyer_name": "علی",
                        "buyer_phone": "09121111111",
                        "items": [{"variant": self.variant.pk, "quantity": 1, "price": 1000}]}),
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Invoice.objects.get(code=res.json()["code"]).status, Invoice.Status.CONFIRMED)
        self.assertEqual(InvoiceItem.objects.count(), 0)
