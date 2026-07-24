from django.contrib import admin

from .models import Campaign, CampaignNotification, CampaignReason, CampaignVote


@admin.register(CampaignReason)
class CampaignReasonAdmin(admin.ModelAdmin):
    list_display = ("code", "campaign_type", "label", "is_active")
    list_filter = ("campaign_type", "is_active")
    search_fields = ("code", "label", "description")
    readonly_fields = ("updated_at",)


class CampaignVoteInline(admin.TabularInline):
    model = CampaignVote
    extra = 0
    raw_id_fields = ("user",)
    readonly_fields = ("created_at",)


@admin.register(Campaign)
class CampaignAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "type",
        "collection",
        "proposer",
        "status",
        "validation_decision",
        "vote_count",
        "votes_required",
        "created_at",
    )
    list_filter = ("type", "status", "validation_decision")
    search_fields = (
        "collection__name",
        "proposer__email",
        "new_film_title",
        "remove_film__title",
    )
    raw_id_fields = ("collection", "proposer", "remove_film", "new_film")
    filter_horizontal = ("reasons",)
    readonly_fields = ("created_at", "updated_at")
    inlines = (CampaignVoteInline,)

    @admin.display(description="Votes")
    def vote_count(self, obj):
        return obj.vote_count


@admin.register(CampaignVote)
class CampaignVoteAdmin(admin.ModelAdmin):
    list_display = ("campaign", "user", "created_at")
    search_fields = ("campaign__collection__name", "user__email")
    readonly_fields = ("created_at",)


@admin.register(CampaignNotification)
class CampaignNotificationAdmin(admin.ModelAdmin):
    list_display = ("campaign", "user", "kind", "created_at", "acknowledged_at")
    list_filter = ("kind",)
    search_fields = ("campaign__collection__name", "user__email")
    readonly_fields = ("created_at",)
