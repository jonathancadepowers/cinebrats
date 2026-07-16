from django.db import migrations, models
from django.utils.text import slugify

# Kept in sync with accounts.models.RESERVED_SLUGS (routes a profile must not
# shadow). Hard-coded here so the migration is frozen against future edits.
RESERVED_SLUGS = {
    "admin", "accounts", "canon", "home", "faq", "lab", "settings",
    "profile", "nav", "deco", "border", "goals", "films", "static", "media",
}


def backfill_profile_slugs(apps, schema_editor):
    """Give every existing user a slug from the text before the @ in their
    email, resolving collisions and reserved words with a numeric suffix."""
    User = apps.get_model("accounts", "User")
    used = set()
    for user in User.objects.all().order_by("id"):
        base = (slugify((user.email or "").split("@")[0]) or "cinephile")[:50]
        slug, n = base, 2
        while slug in RESERVED_SLUGS or slug in used:
            suffix = f"-{n}"
            slug = f"{base[:50 - len(suffix)]}{suffix}"
            n += 1
        user.profile_slug = slug
        used.add(slug)
        user.save(update_fields=["profile_slug"])


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0008_alter_user_managers_remove_user_username_and_more"),
    ]

    operations = [
        # 1) add unique + nullable — existing rows get NULL (Postgres allows
        #    many NULLs under a UNIQUE constraint). Unique index is built once,
        #    here, so the later NOT NULL flip doesn't recreate any index.
        migrations.AddField(
            model_name="user",
            name="profile_slug",
            field=models.SlugField(blank=True, max_length=50, null=True, unique=True),
        ),
        # 2) populate from each user's email local-part
        migrations.RunPython(backfill_profile_slugs, migrations.RunPython.noop),
        # 3) every row now has a value → enforce NOT NULL (no index churn)
        migrations.AlterField(
            model_name="user",
            name="profile_slug",
            field=models.SlugField(blank=True, max_length=50, unique=True),
        ),
    ]
