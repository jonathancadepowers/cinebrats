"""Show every record's primary key in the Django admin change-lists.

Rather than editing each ``ModelAdmin.list_display`` (and missing Django's and
allauth's own admins), we patch the base ``ModelAdmin`` methods once. Because the
patch lives on the base class and the methods are resolved per request, it
applies to every registered admin — ours and third-party — retroactively.

The pk becomes the first column, but the original first column stays the
clickable link (the id is shown as plain text), so existing navigation is
unchanged. Call ``apply()`` from an ``AppConfig.ready()``.
"""

from django.contrib import admin

_orig_get_list_display = admin.ModelAdmin.get_list_display


def _get_list_display(self, request):
    display = list(_orig_get_list_display(self, request))
    pk = self.model._meta.pk.name
    if pk in display or "pk" in display:
        return display
    return [pk, *display]


def _get_list_display_links(self, request, list_display):
    # Honor an explicitly-configured value.
    if self.list_display_links:
        return self.list_display_links
    pk = self.model._meta.pk.name
    original = list(_orig_get_list_display(self, request))
    # If the admin already showed the pk itself, don't touch linking — Django's
    # default (link the first column) applies.
    if pk in original or "pk" in original:
        return None
    # We prepended the pk; keep the first non-pk, non-editable column clickable
    # instead of the id, so existing navigation is unchanged.
    editable = self.list_editable or ()
    for field in list_display:
        if field != pk and field not in editable:
            return [field]
    return [pk]


def apply():
    admin.ModelAdmin.get_list_display = _get_list_display
    admin.ModelAdmin.get_list_display_links = _get_list_display_links
