from django.contrib import admin

from .models import Nomination, Poll, Vote


@admin.register(Nomination)
class NominationAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "vote_count", "created_at")
    list_filter = ("type",)
    search_fields = ("name", "short_description")

    @admin.display(description="Votes")
    def vote_count(self, obj):
        return obj.vote_count


@admin.register(Poll)
class PollAdmin(admin.ModelAdmin):
    list_display = ("label", "status", "created_at")
    list_filter = ("status",)
    filter_horizontal = ("nominations",)


@admin.register(Vote)
class VoteAdmin(admin.ModelAdmin):
    list_display = ("user", "nomination", "type", "poll", "voted_at")
    list_filter = ("poll", "type")
    search_fields = ("user__email", "nomination__name")
