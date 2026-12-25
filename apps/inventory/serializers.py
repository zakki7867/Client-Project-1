from rest_framework import serializers
from apps.accounts.models import User
from .models import Brand, Category, Product, ProductVariant, StockBalance, StockMovement


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ["id", "name", "slug"]
        read_only_fields = ["id", "slug"]


class BrandSerializer(serializers.ModelSerializer):
    class Meta:
        model = Brand
        fields = ["id", "name", "slug"]
        read_only_fields = ["id", "slug"]


class StockBalanceSerializer(serializers.ModelSerializer):
    location_code = serializers.CharField(source="location.code", read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)

    class Meta:
        model = StockBalance
        fields = ["location", "location_code", "location_name", "quantity", "pair_quantity"]


class ProductVariantSerializer(serializers.ModelSerializer):
    current_stock = serializers.IntegerField(read_only=True)
    carton_stock = serializers.IntegerField(read_only=True)
    current_pairs = serializers.IntegerField(read_only=True)
    pairs_stock = serializers.IntegerField(read_only=True)
    available_dozens = serializers.IntegerField(read_only=True)
    available_cartons_equiv = serializers.IntegerField(read_only=True)
    available_stock_display = serializers.CharField(read_only=True)
    units_per_degen = serializers.IntegerField(read_only=True)
    dozens_per_carton = serializers.FloatField(read_only=True)
    purchase_uom_display = serializers.CharField(read_only=True)
    cost_per_dozen = serializers.DecimalField(max_digits=13, decimal_places=3, read_only=True)
    cost_per_carton = serializers.DecimalField(max_digits=13, decimal_places=3, read_only=True)
    is_low_stock = serializers.BooleanField(read_only=True)
    is_out_of_stock = serializers.BooleanField(read_only=True)
    description = serializers.CharField(source="product.description", read_only=True)
    product_code = serializers.CharField(source="product.product_code", read_only=True)
    model_number = serializers.CharField(source="product.style_code", read_only=True)
    model_no = serializers.CharField(source="product.style_code", read_only=True)
    category_name = serializers.CharField(source="product.category.name", read_only=True)
    location_balances = StockBalanceSerializer(many=True, read_only=True)

    class Meta:
        model = ProductVariant
        fields = [
            "id",
            "product",
            "description",
            "product_code",
            "model_number",
            "model_no",
            "category_name",
            "sku",
            "barcode",
            "cost_price",
            "cost_per_dozen",
            "cost_per_carton",
            "wholesale_price",
            "purchase_uom_display",
            "dozens_per_carton",
            "units_per_degen",
            "reorder_level",
            "is_active",
            "current_stock",
            "carton_stock",
            "available_cartons_equiv",
            "available_dozens",
            "current_pairs",
            "pairs_stock",
            "available_stock_display",
            "is_low_stock",
            "is_out_of_stock",
            "location_balances",
        ]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if request and getattr(request.user, "is_authenticated", False):
            if not request.user.has_any_role(User.Role.OWNER, User.Role.MANAGER, User.Role.STOREKEEPER):
                data.pop("cost_price", None)
                data.pop("cost_per_dozen", None)
                data.pop("cost_per_carton", None)
        return data


class ProductSerializer(serializers.ModelSerializer):
    variants = ProductVariantSerializer(many=True, read_only=True)
    category_name = serializers.CharField(source="category.name", read_only=True)
    model_number = serializers.CharField(source="style_code", read_only=True)

    class Meta:
        model = Product
        fields = [
            "id",
            "description",
            "product_code",
            "style_code",
            "model_number",
            "category",
            "category_name",
            "gender",
            "purchase_uom",
            "sale_uom",
            "units_per_degen",
            "unit",
            "status",
            "notes",
            "variants",
        ]


class StockMovementSerializer(serializers.ModelSerializer):
    variant_sku = serializers.CharField(source="variant.sku", read_only=True)
    location_code = serializers.CharField(source="location.code", read_only=True, default="")
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = StockMovement
        fields = [
            "id",
            "variant",
            "variant_sku",
            "location",
            "location_code",
            "movement_type",
            "direction",
            "quantity",
            "signed_quantity",
            "pair_quantity",
            "signed_pair_quantity",
            "reference",
            "reason",
            "notes",
            "username",
            "created_at",
        ]
        read_only_fields = ["id", "signed_quantity", "signed_pair_quantity", "username", "created_at"]
