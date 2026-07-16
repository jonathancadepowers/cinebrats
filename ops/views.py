from django.views.generic import ListView

from scoring.scoring import catalog_stats

from .models import Faq


class FaqListView(ListView):
    model = Faq
    template_name = "faq.html"
    context_object_name = "faqs"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Substitute live catalog figures into any FAQ answer that references
        # them (the Cinephilia Score answer), so the "max score" scales with the
        # database rather than going stale. Tokens are lowercase to avoid any
        # collision with the {{UPPER_CASE}} prompt placeholders in other answers.
        stats = catalog_stats()
        repl = {
            # A Cinephilia Score is always shown to two decimal places.
            "{{max_score}}": f"{stats['max_score']:,.2f}",
            "{{film_count}}": f"{stats['film_count']:,}",
            "{{collection_count}}": str(stats["collection_count"]),
        }
        faqs = list(ctx["faqs"])
        for faq in faqs:
            for token, value in repl.items():
                if token in faq.answer:
                    faq.answer = faq.answer.replace(token, value)
        ctx["faqs"] = faqs
        ctx["object_list"] = faqs
        return ctx
