"""The AI Watch Companion: a ready-made prompt a member can open in the chat
assistant they already use, to ask questions about a film while they watch it.

Nothing here calls a model. The member's own browser opens their own assistant
with the prompt in the link; CineBrats only writes the prompt and remembers
which assistant they prefer (``User.ai_companion_tool``) and the standing note
they want every prompt to carry (``User.ai_companion_note``).

Three things are defined ONCE here, and read by the Watch Guide, the modal and
/settings alike:

* ``TOOLS`` — the assistants on offer and how each takes a prompt in its link,
  plus ``CUSTOM``: the member's own, at an address they give.
* ``OPEN_WEB`` / ``OPEN_APP`` — whether a member wants the assistant's website
  or its desktop app (``User.ai_companion_open_in``), and which assistants have
  an app link to offer at all.
* ``prompt_parts`` / ``compose`` — the wording of the prompt.
* ``clean_note`` — the bounds on the standing note.
"""

from urllib.parse import quote, urlsplit

# How long a member's standing note may be. It rides in a link's query string
# along with the prompt, and a link has practical limits.
NOTE_MAX = 600

# Each assistant: its key (what is stored), its name, where it lives, and the
# link that opens a new chat with a prompt already in the box — ``{q}`` is the
# URL-encoded prompt. ``prefill`` is None for one that takes no prompt in its
# link at all: there the page copies the prompt and opens ``home``, and the
# member pastes.
#
# Checked in a signed-out browser on 18 November 2026: Grok shows the prompt;
# Gemini ignores every query parameter; ChatGPT, Claude and Le Chat only act on
# theirs once signed in (Claude and Le Chat go to a sign-in page first). So the
# page ALWAYS copies the prompt as well as opening the link — whatever a given
# assistant does with the link today, the prompt is one paste away.
#
# ``app`` is the link that opens the assistant's DESKTOP APP with the prompt in
# its box, or None when its maker documents no such link. On 18 November 2026
# only Claude does (claude://claude.ai/new?q=, for macOS, Windows and Linux; the
# prompt is filled in, not sent). ChatGPT's desktop app registers no link scheme
# of its own, and Gemini, Le Chat and Grok publish none. Do not add an ``app``
# link on a guess: a link nothing answers is what the page's fall-back to the
# website exists for, but one that opens an app WITHOUT the prompt is worse
# than the website. Phones are not this setting's business: there the ordinary
# web link is handed to an installed app by the phone itself.
TOOLS = (
    {
        "key": "claude",
        "name": "Claude",
        "home": "https://claude.ai/new",
        "prefill": "https://claude.ai/new?q={q}",
        "app": "claude://claude.ai/new?q={q}",
    },
    {
        "key": "chatgpt",
        "name": "ChatGPT",
        "home": "https://chatgpt.com/",
        "prefill": "https://chatgpt.com/?q={q}",
        "app": None,
    },
    {
        "key": "gemini",
        "name": "Gemini",
        "home": "https://gemini.google.com/app",
        "prefill": None,
        "app": None,
    },
    {
        "key": "mistral",
        "name": "Le Chat (Mistral)",
        "home": "https://chat.mistral.ai/chat",
        "prefill": "https://chat.mistral.ai/chat?q={q}",
        "app": None,
    },
    {
        "key": "grok",
        "name": "Grok",
        "home": "https://grok.com/",
        "prefill": "https://grok.com/?q={q}",
        "app": None,
    },
)
TOOL_KEYS = tuple(t["key"] for t in TOOLS)
TOOL_CHOICES = tuple((t["key"], t["name"]) for t in TOOLS)

# A member may point the companion at an assistant that is not on the list —
# another service, or one they host themselves — by giving its address
# (``User.ai_companion_custom_url``). Where the address contains
# ``CUSTOM_PLACEHOLDER`` the prompt is put there; an address without it is
# simply opened, and the member pastes the prompt the page has copied.
CUSTOM = "custom"
CUSTOM_PLACEHOLDER = "{prompt}"
CUSTOM_URL_MAX = 500

# Where a member wants their assistant opened. Blank is stored for the website
# (the default, and the only answer for an assistant with no app link).
OPEN_WEB = "web"
OPEN_APP = "app"
APP_TOOL_KEYS = tuple(t["key"] for t in TOOLS if t["app"])

_HEAD = """I'm watching the film {film} right now, and I'd like you to be my \
viewing companion.

As I watch, I'm going to ask you questions about it — mostly about things I \
don't understand: the history, the culture, the politics, who someone is, why \
something matters.

How to answer:
- No spoilers. Be very careful not to tell me too much. Always be aware of how \
far into the film I am: with each question I'll tell you roughly where I am, \
and you must not reveal or hint at anything that happens after that point. If \
I haven't told you, ask before you answer.
- If you don't know the answer, say so. Don't make anything up — "I don't \
know" is a fine answer.
- Keep your answers reasonably concise. I'm in the middle of a film."""

_ABOUT = "\n\nAbout me, so you can pitch your answers: "

_TAIL = '\n\nFor now, just reply "Ready" and wait for my first question.'


def tool(key, custom_url=""):
    """The assistant with this key, or None. ``custom`` is built from the
    member's own address, and is None without a usable one."""
    if key == CUSTOM:
        return custom_tool(custom_url)
    return next((t for t in TOOLS if t["key"] == key), None)


def clean_custom_url(raw):
    """A member's own assistant address as ``(url, error)``.

    It becomes a link the page opens, so it must be a plain web address:
    http or https (http is allowed for an assistant someone runs on their own
    machine), a host, no spaces, and bounded. Anything else — above all a
    ``javascript:`` address — is refused. Blank is fine and means "none".
    """
    url = str(raw or "").strip()
    if not url:
        return "", ""
    problem = "Enter a web address that starts with https:// (or http://)."
    if len(url) > CUSTOM_URL_MAX or any(c.isspace() for c in url):
        return "", problem
    try:
        parts = urlsplit(url.replace(CUSTOM_PLACEHOLDER, "prompt"))
    except ValueError:
        return "", problem
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "", problem
    return url, ""


def custom_tool(url):
    """The member's own assistant, in the same shape as an entry of ``TOOLS``
    (named by its host), or None when ``url`` is not a usable address."""
    url, error = clean_custom_url(url)
    if not url or error:
        return None
    host = urlsplit(url.replace(CUSTOM_PLACEHOLDER, "prompt")).hostname or "my AI tool"
    takes_prompt = CUSTOM_PLACEHOLDER in url
    return {
        "key": CUSTOM,
        "name": host,
        "home": url.replace(CUSTOM_PLACEHOLDER, ""),
        "prefill": url.replace(CUSTOM_PLACEHOLDER, "{q}") if takes_prompt else None,
        "app": None,
    }


def clean_open_in(raw, tool_key):
    """What is stored for "open it in": ``OPEN_APP`` only when the member asked
    for the app AND their assistant has an app link; otherwise blank, which
    means the website. So changing to an assistant with no app link quietly
    drops a preference that could no longer be honoured."""
    wants_app = str(raw or "").strip() == OPEN_APP
    return OPEN_APP if wants_app and tool_key in APP_TOOL_KEYS else ""


def clean_note(raw):
    """A member's standing note as it is stored: one tidy block, bounded."""
    text = " ".join(str(raw or "").split())
    return text[:NOTE_MAX]


def prompt_parts(film):
    """The prompt for ``film`` in the three pieces the page assembles:
    everything before the member's note, the words that introduce the note, and
    everything after it. The page joins them itself so the prompt can follow the
    note as the member types it, with no round trip — and leaves the middle out
    entirely when there is no note."""
    year = film.release_date.year if film.release_date else None
    name = f"{film.title} ({year})" if year else film.title
    return {"head": _HEAD.format(film=name), "about": _ABOUT, "tail": _TAIL}


def compose(film, note=""):
    """The whole prompt, exactly as the page assembles it."""
    parts = prompt_parts(film)
    note = clean_note(note)
    middle = parts["about"] + note if note else ""
    return parts["head"] + middle + parts["tail"]


def app_url(key, prompt):
    """The link that opens this assistant's desktop app with the prompt in its
    box, or "" when it has none. The page tries this first for a member who
    chose the app, and falls back to ``launch_url`` when nothing answers."""
    t = tool(key)
    if t is None or not t["app"]:
        return ""
    return t["app"].replace("{q}", quote(prompt, safe=""))


def launch_url(key, prompt, custom_url=""):
    """Where the button sends a member: the assistant's new-chat link with the
    prompt in it, or just its front door when it takes none."""
    t = tool(key, custom_url)
    if t is None:
        return ""
    if not t["prefill"]:
        return t["home"]
    # replace(), not format(): a member's own address may hold other braces.
    return t["prefill"].replace("{q}", quote(prompt, safe=""))
