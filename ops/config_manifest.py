"""A declarative registry of the DB-backed configuration each environment must
have — so drift ("I set this up in dev but forgot in prod") is *detected* instead
of discovered in production.

Every requirement is **required** (there is no "optional" tier). What differs is
where it comes from — its ``kind``:

  • ``seeded`` — created by a data migration, so it travels to every environment
    on ``migrate`` (including the test DB). A miss means a migration didn't run /
    the DB was wiped and not re-seeded. Seeded config MUST be present everywhere,
    so it's what the ``check_config --check`` gate hard-fails on.
  • ``env`` — per-environment / secret (e.g. an LLM API key), entered by hand in
    each environment and never committed. Legitimately absent in dev/CI/a fresh
    prod, so the gate reports it but does NOT fail on it — you set it per env.

Consumers: ``ops/management/commands/check_config.py`` (the gate), the
``check_config_completeness`` system check (``ops/checks.py``), the
``config_health_badge`` nav badge, and the siteadmin "Config Health" page.
Extend by adding to :func:`requirements` — keep it the one place that answers
"what does an environment need?".
"""

from dataclasses import dataclass
from typing import Callable

SEEDED = "seeded"
ENV = "env"

# Prompts the AI pipeline / campaign validation load by name at runtime; a
# missing one silently breaks that build path. Seeded by ai/0011, ai/0013,
# campaigns/0004. (There is no separate "collection_validation" prompt.)
REQUIRED_PROMPTS = (
    "movement_curation",
    "movement_synthesis",
    "auteurs_curation",
    "auteurs_synthesis",
    "lists_curation",
    "lists_synthesis",
    "lists_manual_curation",
    "lists_manual_synthesis",
    "campaign_validation",
    "collection_pairing",
    "auteur_sources",
    "auteur_article",
    "watch_guide",
)

# Settings the app reads with a hard dependency (seeded by campaigns/scoring
# migrations).
REQUIRED_SETTINGS = (
    "campaign_votes_required",
    "campaign_voting_window_days",
    "campaign_max_active_per_collection",
    "campaign_max_active_per_user",
    "ai_uses_per_day",
    "ai_goal_rec_seen_cap",
    "admin_email",
    "tracks_max_per_user",
    "track_max_films",
)

# Settings the app reads but that degrade gracefully to a code-level fallback, so
# they don't NEED to be seeded — hence they're NOT in the manifest above. Listing
# one here is a conscious "won't seed this" decision; the
# ``test_every_code_setting_is_registered`` guard forces every literal Setting key
# used in code to be in REQUIRED_SETTINGS *or* here, so a new setting can't
# silently skip both seeding and this allowlist.
OPTIONAL_SETTINGS = (
    "canon_hero_titles",  # Setting.choice(..., "<fallback>")
    "visitors_last_viewed_at",  # admin "new since last view" marker; code-defaulted to ""
    "visitor_notify_after",  # new-visitor email high-water mark; code-defaulted to ""
)


@dataclass(frozen=True)
class Requirement:
    """One thing an environment must have. ``check`` returns True when satisfied
    in *this* environment (it queries the DB, so call it on demand)."""

    category: str  # display grouping, e.g. "Settings", "Prompts", "LLM API keys"
    label: str  # the specific thing, e.g. a setting key or prompt name
    kind: str  # SEEDED | ENV
    check: Callable[[], bool]
    hint: str = ""

    def evaluate(self):
        """(ok, detail). ``ok`` False + a detail string when the check fails or
        can't run (a check that raises — e.g. can't decrypt an LLM key without
        FIELD_ENCRYPTION_KEY — counts as *not satisfied*, never crashes)."""
        try:
            return bool(self.check()), ""
        except Exception as exc:  # a broken check must not crash the gate
            return False, f"could not verify ({exc.__class__.__name__})"


def _llm_key_present(pk):
    from ai.models import LLM

    llm = LLM.objects.filter(pk=pk).first()
    return bool(llm and (llm.api_key or "").strip())


def requirements():
    """The full manifest for this environment. Lazy model imports keep the module
    import-safe (it's imported by ops.checks at app-ready time)."""
    from accounts.models import TasteQuestion
    from ai.models import LLM, Prompt
    from campaigns.models import CampaignReason, CampaignType
    from ops.models import Faq, Setting
    from scoring.models import ScoringWeightsVersion

    reqs = []

    # ── Settings (seeded) ───────────────────────────────────────────────────
    reqs.extend(
        Requirement(
            "Settings",
            key,
            SEEDED,
            (lambda k=key: Setting.objects.filter(key=k).exists()),
            hint="Seeded by a campaigns/scoring migration — run `migrate`.",
        )
        for key in REQUIRED_SETTINGS
    )

    # ── Campaign Reasons (seeded; ≥1 active per type or that campaign type can't
    #    be created) ────────────────────────────────────────────────────────────
    reqs.extend(
        Requirement(
            "Campaign Reasons",
            f"active reason for “{label}”",
            SEEDED,
            (
                lambda v=value: CampaignReason.objects.filter(
                    campaign_type=v, is_active=True
                ).exists()
            ),
            hint="Seeded by campaigns/0002; add/activate in Campaign Reasons.",
        )
        for value, label in CampaignType.choices
    )

    # ── LLM API keys (env / secret — the real forget-risk) ──────────────────
    reqs.extend(
        Requirement(
            "LLM API keys",
            llm.get_platform_display(),
            ENV,
            (lambda pk=llm.pk: _llm_key_present(pk)),
            hint="Per-environment secret — paste it in LLMs.",
        )
        for llm in LLM.objects.all()
    )

    # ── Analytics API key (env / secret) ────────────────────────────────────
    from django.conf import settings as _settings

    reqs.append(
        Requirement(
            "API keys",
            "Umami analytics API key",
            ENV,
            (lambda: bool((getattr(_settings, "UMAMI_API_KEY", "") or "").strip())),
            hint="Per-environment secret — set UMAMI_API_KEY in .env / Heroku config.",
        )
    )
    reqs.append(
        Requirement(
            "API keys",
            "Resend email API key",
            ENV,
            (lambda: bool((getattr(_settings, "RESEND_API_KEY", "") or "").strip())),
            hint="Per-environment secret — set RESEND_API_KEY in .env / Heroku config.",
        )
    )

    # ── Prompts (seeded; the pipeline loads these by name) ──────────────────
    reqs.extend(
        Requirement(
            "Prompts",
            name,
            SEEDED,
            (lambda n=name: Prompt.objects.filter(name=n).exists()),
            hint="Seeded by ai/0011 · ai/0013 · campaigns/0004 — run `migrate`.",
        )
        for name in REQUIRED_PROMPTS
    )

    # ── Scoring weights (seeded; scoring needs a current version) ───────────
    reqs.append(
        Requirement(
            "Scoring weights",
            "current weights version",
            SEEDED,
            (lambda: ScoringWeightsVersion.objects.exists()),
            hint="Seeded by scoring/0007 — run `migrate`.",
        )
    )

    # ── Profile Questions (seeded content) ──────────────────────────────────
    # ── Taste Questions (seeded content) ────────────────────────────────────
    reqs.append(
        Requirement(
            "Taste Questions",
            "at least one question",
            SEEDED,
            (lambda: TasteQuestion.objects.exists()),
            hint="Seeded by accounts/0039.",
        )
    )

    # ── Guide / FAQ (seeded content) ────────────────────────────────────────
    reqs.append(
        Requirement(
            "Guide (FAQ)",
            "at least one entry",
            SEEDED,
            (lambda: Faq.objects.exists()),
            hint="Seeded by the ops FAQ migrations.",
        )
    )
    reqs.append(
        Requirement(
            "Guide (FAQ)",
            "Letterboxd import entry",
            SEEDED,
            (
                lambda: Faq.objects.filter(
                    slug="how-do-i-import-my-ratings-from-letterboxd", hidden=False
                ).exists()
            ),
            hint="Seeded by ops/0076_faq_letterboxd_import — run `migrate`. Referenced by "
            "the (removed) 'Before we start' modal on /settings; the /guide entry is now "
            "the only explanation of the import flow, so it must exist and stay visible.",
        )
    )

    return reqs


def evaluate():
    """Evaluate every requirement. Returns a list of dicts (JSON/template-ready),
    each: category, label, kind, ok, detail, hint."""
    out = []
    for r in requirements():
        ok, detail = r.evaluate()
        out.append(
            {
                "category": r.category,
                "label": r.label,
                "kind": r.kind,
                "ok": ok,
                "detail": detail,
                "hint": r.hint,
            }
        )
    return out


def seeded_missing(rows=None):
    """The unmet SEEDED requirements — the ones that MUST be present everywhere,
    so a miss is a real problem (a migration that didn't land). Drives the
    ``--check`` gate exit code and the nav badge. Pass pre-evaluated ``rows`` to
    avoid re-querying."""
    rows = evaluate() if rows is None else rows
    return [r for r in rows if not r["ok"] and r["kind"] == SEEDED]
