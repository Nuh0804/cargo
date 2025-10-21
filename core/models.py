# cargo/models.py
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from decimal import Decimal

class Rate(models.Model):
    """Stores configurable rates - only one instance should exist"""
    weight_rate = models.DecimalField(max_digits=10, decimal_places=2, default=40.00, help_text="Rate per unit weight in USD")
    commission_rate = models.DecimalField(max_digits=5, decimal_places=4, default=0.0200, help_text="Commission rate as decimal (e.g., 0.02 = 2%)")
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "Rate Configuration"
        verbose_name_plural = "Rate Configuration"

    def save(self, *args, **kwargs):
        # Ensure only one Rate instance exists
        if not self.pk and Rate.objects.exists():
            raise ValueError("Only one Rate configuration can exist. Please edit the existing one.")
        super().save(*args, **kwargs)

    @classmethod
    def get_current(cls):
        """Get current rates, create default if none exists"""
        rate, created = cls.objects.get_or_create(defaults={
            'weight_rate': 40.00,
            'commission_rate': 0.0200
        })
        return rate

    def __str__(self):
        return f"Weight: ${self.weight_rate}/unit, Commission: {self.commission_rate*100}%"

class UserProfile(models.Model):
    ROLE_CHOICES = [
        ("admin", "Admin"),
        ("agent", "Agent"),
        ("customer", "Customer"),
        ("accountant", "Accountant"),
        ("offshore", "Offshore Personnel"),
    ]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES)

    def __str__(self):
        return f"{self.user.username} ({self.role})"


class Product(models.Model):
    name = models.CharField(max_length=255)
    weight = models.FloatField()
    customer = models.ForeignKey(User, on_delete=models.CASCADE, related_name="customer_products")
    agent = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="agent_products")

    # Auto-calculated fields
    amount = models.DecimalField(max_digits=10, decimal_places=2, editable=False)
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    agent_commission = models.DecimalField(max_digits=10, decimal_places=2, editable=False)

    # Rate tracking fields - store the rates used for this product
    rate_used = models.DecimalField(max_digits=10, decimal_places=2, help_text="Weight rate used for this product")
    commission_rate_used = models.DecimalField(max_digits=5, decimal_places=4, help_text="Commission rate used for this product")

    shipped = models.BooleanField(default=False)
    is_paid = models.BooleanField(default=False)
    is_received = models.BooleanField(default=False)

    created_at = models.DateTimeField(default=timezone.now)

    def save(self, *args, **kwargs):
        # Get current rates if not set
        current_rate = Rate.get_current()
        if not self.rate_used:
            self.rate_used = current_rate.weight_rate
        if not self.commission_rate_used:
            self.commission_rate_used = current_rate.commission_rate
        
        # Calculate amount and commission
        self.amount = Decimal(self.weight) * self.rate_used
        self.agent_commission = Decimal(self.amount) * self.commission_rate_used

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} for {self.customer.username}"

    @property
    def outstanding_balance(self):
        return self.amount - self.amount_paid
