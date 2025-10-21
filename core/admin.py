# cargo/admin.py
from django.utils import timezone
from django.contrib import admin
from django.db.models import Sum
from django.http import HttpResponse
from django.core.mail import send_mail
from django.contrib.auth.models import User
from django.conf import settings
import csv
from .models import Product, UserProfile, Rate

@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "customer", "agent", "weight", "rate_used", "amount", "amount_paid", "agent_commission", "shipped", "is_received", "created_at")
    list_filter = ("shipped", "is_paid", "is_received", "created_at")
    readonly_fields = ("amount", "agent_commission", "rate_used", "commission_rate_used")

    actions = ["export_revenue_report"]

    def get_actions(self, request):
        """Only allow accountants and superusers to see the export action."""
        actions = super().get_actions(request) or {}
        # if user is superuser keep the action, otherwise check profile
        if request.user.is_superuser:
            return actions

        if not hasattr(request.user, "profile"):
            # no profile -> no actions
            actions.pop("export_revenue_report", None)
            return actions

        if request.user.profile.role != "accountant":
            actions.pop("export_revenue_report", None)

        return actions

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        # Customize the customer and agent dropdowns
        if db_field.name == "customer":
            customer_ids = UserProfile.objects.filter(role="customer").values_list("user_id", flat=True)
            kwargs["queryset"] = User.objects.filter(id__in=customer_ids)
        elif db_field.name == "agent":
            agent_ids = UserProfile.objects.filter(role="agent").values_list("user_id", flat=True)
            kwargs["queryset"] = User.objects.filter(id__in=agent_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


    def get_queryset(self, request):
        """
        Limit visible products based on user role.
        """
        qs = super().get_queryset(request)
        user = request.user

        # Superuser sees everything
        if user.is_superuser:
            return qs

        # Check if user has profile
        if not hasattr(user, "profile"):
            return qs.none()

        role = user.profile.role

        if role == "agent":
            # Agent sees only their assigned products
            return qs.filter(agent=user)
        elif role in ["accountant", "offshore"]:
            # Both can view all products
            return qs
        else:
            # Default fallback (customers etc.)
            return qs.none()

    def has_add_permission(self, request):
        """
        Offshore personnel and admins can add products.
        """
        if request.user.is_superuser:
            return True
        if hasattr(request.user, "profile") and request.user.profile.role == "offshore":
            return True
        return False

    def has_change_permission(self, request, obj=None):
        """
        Accountant can only edit amount fields,
        Offshore can't edit existing, Agents can't edit.
        """
        if request.user.is_superuser:
            return True

        if not hasattr(request.user, "profile"):
            return False

        role = request.user.profile.role

        if role == "accountant":
            # Accountant can edit but only certain fields
            return True
        elif role == "offshore":
            # Offshore cannot edit existing products
            return False
        elif role == "agent":
            # Agents cannot edit
            return False

        return False

    def get_readonly_fields(self, request, obj=None):
        """
        Control which fields are editable based on role.
        """
        if request.user.is_superuser:
            return []

        if not hasattr(request.user, "profile"):
            return [f.name for f in self.model._meta.fields]

        role = request.user.profile.role

        if role == "agent":
            # Agents see all fields as read-only
            return [f.name for f in self.model._meta.fields]

        if role == "accountant":
            # Accountant can only edit amount_paid
            editable = ["amount_paid"]
            all_fields = [f.name for f in self.model._meta.fields]
            return [f for f in all_fields if f not in editable]

        if role == "offshore":
            # Offshore can't edit products after creation
            if obj:  # editing an existing product
                return [f.name for f in self.model._meta.fields]
            return []  # when adding a new one, all fields editable

        return [f.name for f in self.model._meta.fields]

    def has_delete_permission(self, request, obj=None):
        """
        Only admin can delete.
        """
        return request.user.is_superuser

    def export_revenue_report(self, request, queryset):
        """Export a richer CSV report including:
        - Detailed product list ordered by created_at
        - Monthly summary (expected vs received)
        - Unpaid products list and totals
        - Agent totals (amount expected and amount paid)

        This action is restricted via `get_actions` to accountants and superusers.
        """

        # Ensure queryset ordered by time for detail rows
        products_qs = queryset.select_related("customer", "agent").order_by("created_at")

        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="revenue_report_detailed_{timezone.now().strftime("%Y%m%d")}.csv"'

        writer = csv.writer(response)

        # Section 1: Detailed products
        writer.writerow([
            "Created At",
            "Product ID",
            "Name",
            "Customer",
            "Agent",
            "Weight",
            "Weight Rate Used",
            "Commission Rate Used",
            "Amount Expected",
            "Amount Paid",
            "Agent Commission",
            "Is Paid",
            "Shipped",
            "Received",
        ])

        for p in products_qs:
            created = timezone.localtime(p.created_at).strftime("%Y-%m-%d %H:%M:%S") if p.created_at else ""
            writer.writerow([
                created,
                p.pk,
                p.name,
                p.customer.username if p.customer else "",
                p.agent.username if p.agent else "",
                float(p.weight or 0),
                float(p.rate_used or 0),
                float(p.commission_rate_used or 0),
                float(p.amount or 0),
                float(p.amount_paid or 0),
                float(p.agent_commission or 0),
                bool(p.is_paid),
                bool(p.shipped),
                bool(p.is_received),
            ])

        writer.writerow([])

        # Section 2: Monthly summaries (expected vs received)
        writer.writerow(["-- Monthly Summary --"])
        writer.writerow(["Year", "Month", "Total Expected", "Total Received", "Total Unpaid"])

        monthly = queryset.values("created_at__year", "created_at__month").annotate(
            total_expected=Sum("amount"),
            total_received=Sum("amount_paid"),
        ).order_by("created_at__year", "created_at__month")

        for m in monthly:
            # handle None and compute unpaid as expected - received
            te = float(m["total_expected"] or 0)
            tr = float(m["total_received"] or 0)
            tu = te - tr
            writer.writerow([m["created_at__year"], m["created_at__month"], te, tr, tu])

        writer.writerow([])

        # Section 3: Unpaid products (detailed)
        writer.writerow(["-- Unpaid Products --"]) 
        writer.writerow(["Created At", "Product ID", "Name", "Customer", "Agent", "Weight", "Rate Used", "Amount Expected", "Amount Paid", "Balance"])

    # Build unpaid list by iterating through products and checking balance
        unpaid_found = False
        for p in products_qs:
            balance = float((p.amount) - (p.amount_paid))
            if balance > 0 and p.is_paid == False:
                unpaid_found = True
                created = timezone.localtime(p.created_at).strftime("%Y-%m-%d %H:%M:%S") if p.created_at else ""
                writer.writerow([created, p.pk, p.name, p.customer.username if p.customer else "", p.agent.username if p.agent else "", float(p.weight or 0), float(p.rate_used or 0), float(p.amount or 0), float(p.amount_paid or 0), balance])

        if not unpaid_found:
            writer.writerow(["No unpaid products in selection"])

        writer.writerow([])

        # Section 4: Agent totals
        writer.writerow(["-- Agent Totals --"]) 
        writer.writerow(["Agent", "Total Expected", "Total Received", "Total Unpaid", "Total Commission Earned"])

        # build a mapping of agent -> totals
        agent_totals = {}
        for p in products_qs:
            agent = p.agent.username if p.agent else "(unassigned)"
            totals = agent_totals.setdefault(agent, {"expected": 0.0, "received": 0.0, "commission": 0.0})
            totals["expected"] += float(p.amount or 0)
            totals["received"] += float(p.amount_paid or 0)
            totals["commission"] += float(p.agent_commission or 0)

        for agent, totals in agent_totals.items():
            expected = totals["expected"]
            received = totals["received"]
            commission = totals["commission"]
            unpaid = expected - received
            writer.writerow([agent, expected, received, unpaid, commission])

        writer.writerow([])

        # Section 5: Overall totals
        writer.writerow(["-- Overall Totals --"]) 
        total_expected = float(queryset.aggregate(total=Sum("amount"))["total"] or 0)
        total_received = float(queryset.aggregate(total=Sum("amount_paid"))["total"] or 0)
        total_commission = float(queryset.aggregate(total=Sum("agent_commission"))["total"] or 0)
        total_unpaid = total_expected - total_received
        writer.writerow(["Total Expected", "Total Received", "Total Unpaid", "Total Commission"])
        writer.writerow([total_expected, total_received, total_unpaid, total_commission])

        return response

    export_revenue_report.short_description = "Export Revenue Report (CSV)"

    def save_model(self, request, obj, form, change):
        old = None
        if obj.pk:
            old = Product.objects.get(pk=obj.pk)

        super().save_model(request, obj, form, change)

        # Email on shipped
        if old and not old.shipped and obj.shipped:
            send_mail(
                "Your product has been shipped",
                f"Dear {obj.customer.username}, your product {obj.name} has been shipped.",
                settings.DEFAULT_FROM_EMAIL,
                [obj.customer.email, obj.agent.email if obj.agent else None],
                fail_silently=True,
            )

        # Email on received
        if old and not old.is_received and obj.is_received:
            send_mail(
                "Your product has arrived",
                f"Dear {obj.customer.username}, your product {obj.name} has arrived.",
                settings.DEFAULT_FROM_EMAIL,
                [obj.customer.email, obj.agent.email if obj.agent else None],
                fail_silently=True,
            )

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "role")
    list_filter = ("role",)
    search_fields = ("user__username", "role")
    ordering = ("user__username",)

    def has_add_permission(self, request):
        if request.user.is_superuser:
            return True
        if hasattr(request.user, "profile") and request.user.profile.role == "offshore":
            return True
        return False

@admin.register(Rate)
class RateAdmin(admin.ModelAdmin):
    list_display = ("weight_rate", "commission_rate", "updated_at", "updated_by")
    readonly_fields = ("updated_at", "updated_by")
    
    def has_add_permission(self, request):
        # Only allow adding if no Rate exists
        return request.user.is_superuser and not Rate.objects.exists()
    
    def has_change_permission(self, request, obj=None):
        # Only superuser can change rates
        return request.user.is_superuser
    
    def has_delete_permission(self, request, obj=None):
        # Never allow deletion of rates
        return False
    
    def has_view_permission(self, request, obj=None):
        # Everyone can view rates
        return True
    
    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)
