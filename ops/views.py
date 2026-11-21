from django.conf import settings
from django.http import HttpResponse, HttpResponseNotFound
from django.views.generic import ListView

from scoring.scoring import catalog_stats, example_values

from .models import Faq
from .seo import page_seo


def apple_domain_association(request):
    """Serve Apple's Sign-in-with-Apple domain-verification token at
    /.well-known/apple-developer-domain-association.txt.

    The content is the file Apple hands you during domain verification. It's
    read from the ``APPLE_DOMAIN_ASSOCIATION`` env var so it can be set/rotated
    without a redeploy; until it's set, this 404s.
    """
    content = getattr(settings, "APPLE_DOMAIN_ASSOCIATION", "") or ""
    if not content.strip():
        return HttpResponseNotFound("Not configured.")
    return HttpResponse(content, content_type="text/plain")


class FaqListView(ListView):
    model = Faq
    template_name = "faq.html"
    context_object_name = "faqs"

    def get_queryset(self):
        # hidden entries stay in the DB/admin but never render on /guide
        return super().get_queryset().filter(hidden=False)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Substitute live catalog figures into any FAQ answer that references
        # them (the Cinephilia Score answer), so the "max score" scales with the
        # database rather than going stale. Tokens are lowercase to avoid any
        # collision with the {{UPPER_CASE}} prompt placeholders in other answers.
        stats = catalog_stats()
        ex = example_values()
        repl = {
            # A Cinephilia Score is always shown to two decimal places.
            "{{max_score}}": f"{stats['max_score']:,.2f}",
            "{{film_count}}": f"{stats['film_count']:,}",
            "{{collection_count}}": str(stats["collection_count"]),
            # Worked-example figures, computed live from the current weights.
            "{{ex_ordinary}}": ex["ordinary"],
            "{{ex_movement_spine}}": ex["movement_spine"],
            "{{ex_two_lists_spine}}": ex["two_lists_spine"],
            "{{ex_docs_size}}": str(ex["docs_size"]),
            "{{ex_docs_bonus}}": ex["docs_bonus"],
            "{{ex_spine_size}}": str(ex["spine_size"]),
            "{{ex_spine_bonus}}": ex["spine_bonus"],
        }
        faqs = list(ctx["faqs"])
        for faq in faqs:
            for token, value in repl.items():
                if token in faq.answer:
                    faq.answer = faq.answer.replace(token, value)
        ctx["faqs"] = faqs
        ctx["object_list"] = faqs
        # Logged-out visitors get the learn-more toast + its pitch modal, which
        # needs the poster/collection context (see catalog.views.pitch_modal_context).
        if not self.request.user.is_authenticated:
            from catalog.views import pitch_modal_context

            ctx.update(pitch_modal_context())
        ctx["seo"] = page_seo(self.request, "guide")
        return ctx
