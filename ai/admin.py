from django import forms
from django.contrib import admin

from .models import LLM, AuteurArticle, AuteurSource, LLMLog, Orchestration, Prompt


class LLMAdminForm(forms.ModelForm):
    # Override the encrypted field with a masked input so the stored key is
    # never rendered as plaintext in the admin. Leave blank to keep the current
    # key; type a new value to replace it.
    api_key = forms.CharField(
        required=False,
        widget=forms.PasswordInput(
            render_value=False, attrs={"autocomplete": "new-password"}
        ),
        help_text="Encrypted at rest. Leave blank to keep the existing key; enter a value to replace it.",
    )

    class Meta:
        model = LLM
        fields = "__all__"

    def clean_api_key(self):
        val = self.cleaned_data.get("api_key", "")
        if not val and self.instance and self.instance.pk:
            return self.instance.api_key  # keep existing
        return val


@admin.register(LLM)
class LLMAdmin(admin.ModelAdmin):
    form = LLMAdminForm
    list_display = ("platform", "model", "has_api_key")
    list_filter = ("platform",)

    @admin.display(boolean=True, description="API key")
    def has_api_key(self, obj):
        return bool(obj.api_key)


@admin.register(Prompt)
class PromptAdmin(admin.ModelAdmin):
    list_display = ("name", "description")
    search_fields = ("name",)


@admin.register(Orchestration)
class OrchestrationAdmin(admin.ModelAdmin):
    list_display = ("id", "status", "lens", "collection", "created_at", "updated_at")
    list_filter = ("status",)
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at")


@admin.register(LLMLog)
class LLMLogAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "orchestration",
        "direction",
        "llm",
        "input_tokens",
        "output_tokens",
        "status",
        "timestamp",
    )
    list_filter = ("direction", "llm", "status")
    date_hierarchy = "timestamp"
    readonly_fields = ("timestamp",)


@admin.register(AuteurSource)
class AuteurSourceAdmin(admin.ModelAdmin):
    list_display = ("title", "collection", "kind", "origin", "status", "created_at")
    list_filter = ("status", "origin", "kind")
    search_fields = ("title", "url", "collection__name")
    readonly_fields = ("created_at",)


@admin.register(AuteurArticle)
class AuteurArticleAdmin(admin.ModelAdmin):
    list_display = ("collection", "updated_at")
    readonly_fields = ("updated_at",)
