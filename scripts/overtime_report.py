#!/usr/bin/env python3
"""Report GitHub activity outside working hours as Markdown. Read-only.

Needs Python 3.8+ and the GitHub CLI (`gh auth login`). Run with --help for options.
"""
import argparse
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone

# Commits written up to this many days before the period are still checked, so
# that work uploaded late (written Monday, pushed Wednesday) is not lost.
LOOKBACK_DAYS = 7
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
ZERO = re.compile(r"^0+$")

# kind -> (plain-language action, summary column)
KINDS = {
    "commit": ("Uploaded a code change", "Code changes"),
    "merge_commit": ("Uploaded a merge of code versions", "Code changes"),
    "pr_opened": ("Opened a pull request", "PRs opened"),
    "review_requested": ("Asked for a review", "Review requests"),
    "approved": ("Reviewed and approved", "Reviews"),
    "changes_requested": ("Reviewed and asked for changes", "Reviews"),
    "reviewed": ("Reviewed with notes", "Reviews"),
    "dismissed": ("Gave a review (later dismissed)", "Reviews"),
    "pr_comment": ("Commented on a pull request", "Comments"),
    "code_comment": ("Commented on a line of code", "Comments"),
    "commit_comment": ("Commented on a code change", "Comments"),
    "issue_comment": ("Commented on an issue", "Comments"),
    "merged": ("Merged a pull request", "Other PR actions"),
    "closed": ("Closed a pull request", "Other PR actions"),
    "reopened": ("Reopened a pull request", "Other PR actions"),
    "ready_for_review": ("Marked a pull request ready for review", "Other PR actions"),
    "convert_to_draft": ("Moved a pull request back to draft", "Other PR actions"),
}
COLUMNS = ["Code changes", "PRs opened", "Review requests", "Reviews", "Comments", "Other PR actions"]


class ApiError(Exception):
    pass


def gh(path, jq=None, paginate=False):
    """Call the GitHub API and return every JSON value in the output."""
    cmd = ["gh", "api", path]
    if paginate:
        cmd.append("--paginate")
    if jq:
        cmd += ["--jq", jq]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        sys.exit("Error: GitHub CLI 'gh' not found. Install it, then run: gh auth login")
    if res.returncode != 0:
        raise ApiError((res.stderr.strip() or "unknown error").splitlines()[0])
    text, pos, out, dec = res.stdout, 0, [], json.JSONDecoder()
    while True:
        while pos < len(text) and text[pos].isspace():
            pos += 1
        if pos >= len(text):
            return out
        value, pos = dec.raw_decode(text, pos)
        out.append(value)


# ---------- options ----------

def parse_tz(raw):
    m = re.match(r"^(?:UTC|GMT)?\s*(?:([+-])?(\d{1,2})(?::?([0-5]\d))?)?$", raw.strip(), re.I)
    if not m or not raw.strip():
        raise ValueError("invalid timezone '%s', use for example +7, -5 or +05:30" % raw)
    sign = -1 if m.group(1) == "-" else 1
    minutes = sign * (int(m.group(2) or 0) * 60 + int(m.group(3) or 0))
    if not -12 * 60 <= minutes <= 14 * 60:
        raise ValueError("timezone must be between -12 and +14")
    return timezone(timedelta(minutes=minutes))


def tz_label(tz):
    minutes = int(tz.utcoffset(None).total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    return "UTC%s%02d:%02d" % (sign, abs(minutes) // 60, abs(minutes) % 60)


def parse_clock(raw):
    m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", raw)
    if not m:
        raise ValueError("invalid time '%s', use HH:MM" % raw)
    return int(m.group(1)) * 60 + int(m.group(2))


def parse_work_days(raw):
    days = set()
    for part in raw.lower().replace(" ", "").split(","):
        if not part:
            continue
        ends = part.split("-")
        if len(ends) > 2 or any(e not in DAYS for e in ends):
            raise ValueError("invalid work days '%s', use for example mon-fri or mon,tue,sat" % raw)
        a, b = DAYS.index(ends[0]), DAYS.index(ends[-1])
        days.update((a + i) % 7 for i in range((b - a) % 7 + 1))
    if not days:
        raise ValueError("--work-days is empty")
    return days


def split_list(values):
    return [p.strip() for v in values or [] for p in v.split(",") if p.strip()]


def parse_repo(raw):
    name = re.sub(r"^(https?://github\.com/|git@github\.com:)", "", raw)
    name = re.sub(r"(\.git)?/*$", "", name)
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", name):
        raise ValueError("repository '%s' must be written as owner/repo" % raw)
    return name


def parse_args(argv=None):
    p = argparse.ArgumentParser(allow_abbrev=False, description="GitHub activity outside working hours.")
    p.add_argument("--repo", "--repos", "--repository", "--repositories", dest="repos", action="append",
                   help="owner/repo, comma-separated or repeated; any mix of organisations (required)")
    p.add_argument("--users", "--user", dest="users", action="append", help="GitHub logins (default: everyone)")
    p.add_argument("--timezone", "--tz", default="0", help="offset from UTC, e.g. +7, -5, +05:30 (default 0)")
    p.add_argument("--start-date", help="YYYY-MM-DD (default: yesterday)")
    p.add_argument("--end-date", help="YYYY-MM-DD, included (default: today)")
    p.add_argument("--work-start-at", default="10:00", help="default 10:00")
    p.add_argument("--work-end-at", default="18:00", help="default 18:00")
    p.add_argument("--work-days", default="mon-fri", help="default mon-fri; use mon-sun to ignore weekends")
    p.add_argument("--include-bots", action="store_true", help="include automated accounts")
    p.add_argument("--output", help="report file (default overtime-report_START_END.md)")
    a = p.parse_args(argv)
    try:
        a.repos = list(dict.fromkeys(parse_repo(r) for r in split_list(a.repos)))
        if not a.repos:
            raise ValueError("give at least one repository with --repo=owner/repo")
        a.users = {u.lstrip("@").lower() for u in split_list(a.users)}
        a.tz = parse_tz(a.timezone or "0")
        a.ws = parse_clock(a.work_start_at or "10:00")
        a.we = parse_clock(a.work_end_at or "18:00")
        if a.ws >= a.we:
            raise ValueError("--work-start-at must be earlier than --work-end-at")
        a.days = parse_work_days(a.work_days or "mon-fri")
        today = datetime.now(a.tz).date()
        a.end = date.fromisoformat(a.end_date) if a.end_date else today
        if a.start_date:
            a.start = date.fromisoformat(a.start_date)
        else:
            a.start = min(today - timedelta(days=1), a.end - timedelta(days=1))
        if a.start > a.end:
            raise ValueError("start date %s is after end date %s" % (a.start, a.end))
    except ValueError as exc:
        p.error(str(exc))
    return a


# ---------- collection ----------

def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def login(user):
    return (user or {}).get("login") or "unknown"


class Collector:
    def __init__(self, args):
        self.a = args
        self.since = datetime.combine(args.start, time(), args.tz).astimezone(timezone.utc)
        self.until = datetime.combine(args.end + timedelta(days=1), time(), args.tz).astimezone(timezone.utc)
        self.events, self.warnings, self.bots = [], [], set()
        self.bot_events = 0

    def iso(self, dt):
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def note_bot(self, *users):
        for u in users:
            if u and (u.get("type") == "Bot" or u.get("login", "").endswith("[bot]")):
                self.bots.add(u["login"].lower())

    def is_bot(self, name):
        return name.lower() in self.bots or name.endswith("[bot]")

    def add(self, repo, kind, when, person, text, url, **extra):
        when = parse_ts(when)
        if not when or not self.since <= when < self.until:
            return
        # "involved" lets a commit match its author as well as its uploader.
        involved = [person] + ([extra["author"]] if extra.get("author") else [])
        if self.a.users:
            match = [n for n in involved if n.lower() in self.a.users]
            if not match:
                return
            person = match[0]
        elif self.is_bot(person) and not self.a.include_bots:
            self.bot_events += 1
            return
        local = when.astimezone(self.a.tz)
        minute = local.hour * 60 + local.minute
        if local.weekday() not in self.a.days:
            slot = "Non-working day"
        elif minute < self.a.ws:
            slot = "Before work"
        elif minute >= self.a.we:
            slot = "After work"
        else:
            slot = None
        self.events.append(dict(repo=repo, kind=kind, local=local, person=person, slot=slot,
                                text=text or "", url=url or "", **extra))

    def attempt(self, repo, what, func):
        """Run one part of the collection; record a gap instead of hiding it."""
        try:
            func()
        except ApiError as exc:
            self.warnings.append("%s: could not read %s (%s)" % (repo, what, exc))

    def repo(self, repo):
        try:
            gh("repos/%s" % repo)
        except ApiError as exc:
            self.warnings.append("%s: repository NOT checked (%s)" % (repo, exc))
            return False
        self.attempt(repo, "code uploads", lambda: self.commits(repo))
        self.attempt(repo, "pull requests", lambda: self.pulls(repo))
        self.attempt(repo, "comments", lambda: self.comments(repo))
        return True

    def commits(self, repo):
        floor = self.since - timedelta(days=LOOKBACK_DAYS)
        pushes = gh("repos/%s/activity?per_page=100" % repo, ".[]", paginate=True)
        pushes = [p for p in pushes if p.get("activity_type") != "branch_deletion"
                  and floor <= parse_ts(p["timestamp"]) < self.until]
        seen = set()
        for push in sorted(pushes, key=lambda p: parse_ts(p["timestamp"])):
            self.note_bot(push.get("actor"))
            before, after = push["before"], push["after"]
            if ZERO.match(before):  # new branch: list its history, even if merged since
                path = "repos/%s/commits?sha=%s&since=%s&per_page=100" % (repo, after, self.iso(floor))
                jq = ".[]"
            else:
                path = "repos/%s/compare/%s...%s?per_page=100" % (repo, before, after)
                jq = ".commits[]"
            try:
                commits = gh(path, jq, paginate=True)
            except ApiError as exc:
                self.warnings.append("%s: one upload at %s could not be opened (%s)"
                                     % (repo, push["timestamp"], exc))
                continue
            for c in commits:
                info = c["commit"]
                if parse_ts(info["committer"]["date"]) < floor:
                    continue
                self.note_bot(c.get("author"))
                author = (c.get("author") or {}).get("login") or info["author"]["name"]
                message = info["message"].split("\n")[0]
                key = (author, info["author"]["date"], message)  # same change after a rebase
                if key in seen:
                    continue
                seen.add(key)
                uploader = login(push.get("actor"))
                self.add(repo, "merge_commit" if len(c.get("parents", [])) > 1 else "commit",
                         push["timestamp"], uploader, message, c.get("html_url"),
                         author=author, uploader=uploader, sha=c["sha"][:8],
                         branch=push["ref"].replace("refs/heads/", ""),
                         written=parse_ts(info["author"]["date"]).astimezone(self.a.tz))

    def pulls(self, repo):
        page = 1
        while True:
            batch = gh("repos/%s/pulls?state=all&sort=updated&direction=desc&per_page=100&page=%d"
                       % (repo, page), ".[]")
            for pr in batch:
                if parse_ts(pr["updated_at"]) >= self.since and parse_ts(pr["created_at"]) < self.until:
                    self.pull(repo, pr)
            if len(batch) < 100 or parse_ts(batch[-1]["updated_at"]) < self.since:
                return
            page += 1

    def pull(self, repo, pr):
        n, url = pr["number"], pr["html_url"]
        title = "#%d %s" % (n, pr["title"])
        self.note_bot(pr.get("user"))
        self.add(repo, "pr_opened", pr["created_at"], login(pr.get("user")), title, url)

        def timeline():
            items = gh("repos/%s/issues/%d/timeline?per_page=100" % (repo, n), ".[]", paginate=True)
            merged_at = {e.get("created_at") for e in items if e.get("event") == "merged"}
            for e in items:
                kind = e.get("event")
                if kind not in ("review_requested", "merged", "closed", "reopened",
                                "ready_for_review", "convert_to_draft"):
                    continue
                if kind == "closed" and e.get("created_at") in merged_at:
                    continue  # merging also closes; count it once
                actor = (e.get("review_requester") if kind == "review_requested" else None) or e.get("actor")
                self.note_bot(actor)
                text = title
                if kind == "review_requested":
                    who = (e.get("requested_reviewer") or {}).get("login") \
                        or "team " + (e.get("requested_team") or {}).get("name", "unknown")
                    text = "%s (reviewer: %s)" % (title, who)
                self.add(repo, kind, e.get("created_at"), login(actor), text, url)

        def reviews():
            for r in gh("repos/%s/pulls/%d/reviews?per_page=100" % (repo, n), ".[]", paginate=True):
                state, body = r.get("state"), (r.get("body") or "").strip()
                # An empty "commented" review only wraps line comments, counted separately.
                if state == "PENDING" or (state == "COMMENTED" and not body):
                    continue
                kind = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested",
                        "DISMISSED": "dismissed"}.get(state, "reviewed")
                self.note_bot(r.get("user"))
                self.add(repo, kind, r.get("submitted_at"), login(r.get("user")),
                         "%s: %s" % (title, body) if body else title, r.get("html_url"))

        self.attempt(repo, "history of PR #%d" % n, timeline)
        self.attempt(repo, "reviews of PR #%d" % n, reviews)

    def comments(self, repo):
        since = self.iso(self.since)
        for path, kind in (("issues/comments", None), ("pulls/comments", "code_comment"),
                           ("comments", "commit_comment")):
            for c in gh("repos/%s/%s?since=%s&per_page=100" % (repo, path, since), ".[]", paginate=True):
                self.note_bot(c.get("user"))
                k = kind or ("pr_comment" if "/pull/" in c["html_url"] else "issue_comment")
                self.add(repo, k, c["created_at"], login(c.get("user")), c.get("body"), c["html_url"])


# ---------- report ----------

def cell(text, limit=160):
    text = " ".join(str(text).split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    # Commit and comment text is written by others: keep it from forming markup.
    for ch in "\\`*_[]|":
        text = text.replace(ch, "\\" + ch)
    return text.replace("<", "&lt;").replace(">", "&gt;")


def clock(minutes):
    return "%02d:%02d" % divmod(minutes, 60)


def plural(n, word, many=None):
    return "%d %s" % (n, word if n == 1 else many or word + "s")


def table(head, rows):
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return out + ["| " + " | ".join(str(v) for v in r) + " |" for r in rows]


def late_night(e):
    return e["local"].hour >= 22 or e["local"].hour < 6


def render(a, col, checked):
    now = datetime.now(a.tz)
    events = sorted(col.events, key=lambda e: e["local"])
    off = [e for e in events if e["slot"]]
    people = defaultdict(list)
    for e in off:
        people[e["person"]].append(e)
    order = sorted(people, key=lambda p: (-len(people[p]), p.lower()))
    work_days = ", ".join(DAYS[d].title() for d in sorted(a.days))
    who = ", ".join(sorted(a.users)) if a.users else "everyone with activity"

    md = ["# Overtime Report", ""]
    md += table(["Item", "Value"], [
        ["Period", "%s to %s (both days included)" % (a.start.strftime("%a %d %b %Y"), a.end.strftime("%a %d %b %Y"))],
        ["Time zone", tz_label(a.tz)],
        ["Working hours", "%s–%s, %s" % (clock(a.ws), clock(a.we), work_days)],
        ["Repositories checked", ", ".join(checked)],
        ["People", cell(who, 1000)],
        ["Report created", now.strftime("%d %b %Y %H:%M")],
    ])
    if a.end >= now.date():
        md += ["", "> The period is not over yet. Activity after the creation time above is not included."]
    if col.warnings:
        md += ["", "## ⚠ This report is incomplete", "",
               "Some data could not be read, so the real numbers may be higher.", ""]
        md += ["- " + cell(w, 300) for w in col.warnings]

    md += ["", "## In plain words", ""]
    if not off:
        md.append("No activity outside working hours was found in the data that could be read "
                  "(%s recorded in total)." % plural(len(events), "activity", "activities"))
    else:
        md.append("**%s** had **%s outside working hours**, out of %d recorded in total." % (
            plural(len(people), "person", "people"), plural(len(off), "activity", "activities"), len(events)))
        md.append("")
        for p in order:
            es = people[p]
            slots = Counter(e["slot"] for e in es)
            parts = ", ".join("%d %s" % (slots[s], label) for s, label in (
                ("Before work", "before work"), ("After work", "after work"),
                ("Non-working day", "on a non-working day")) if slots[s])
            nights = sum(map(late_night, es))
            latest = max(es, key=lambda e: (e["local"].hour - 6) % 24 * 60 + e["local"].minute)
            md.append("- **%s**: %s on %s (%s)%s. Latest time of day: %s." % (
                cell(p), plural(len(es), "activity", "activities"),
                plural(len({e["local"].date() for e in es}), "day"), parts,
                "; %d between 22:00 and 06:00" % nights if nights else "",
                latest["local"].strftime("%H:%M on %a %d %b")))

    md += ["", "## What the work was about", "", "<!-- WORK_SUMMARY -->"]

    if off:
        md += ["", "## Numbers by person", "", "Outside working hours only.", ""]
        rows = []
        for p in order:
            c = Counter(KINDS[e["kind"]][1] for e in people[p])
            rows.append([cell(p), len(people[p])] + [c[k] for k in COLUMNS])
        md += table(["Person", "Total"] + COLUMNS, rows)

        md += ["", "## Numbers by day", ""]
        by_day = defaultdict(list)
        for e in off:
            by_day[e["local"].date()].append(e)
        md += table(["Date", "Activities", "People"], [
            [d.strftime("%a %d %b %Y"), len(es), cell(", ".join(sorted({e["person"] for e in es})), 1000)]
            for d, es in sorted(by_day.items())])

        md += ["", "## Every activity outside working hours"]
        for p in order:
            md += ["", "### " + cell(p), ""]
            rows = []
            for e in people[p]:
                what = KINDS[e["kind"]][0]
                detail = cell(e["text"])
                if "sha" in e:
                    extra = ["written %s" % e["written"].strftime("%d %b %H:%M")]
                    if e["author"] != p:
                        extra.append("author %s" % cell(e["author"]))
                    if e["uploader"] != p:
                        extra.append("uploaded by %s" % cell(e["uploader"]))
                    extra.append("branch %s" % cell(e["branch"]))
                    detail += " (%s)" % "; ".join(extra)
                link = "[%s](%s)" % (e.get("sha", "open"), e["url"]) if e["url"] else "–"
                rows.append([e["local"].strftime("%a %d %b"), e["local"].strftime("%H:%M"),
                             e["slot"], what, e["repo"], detail, link])
            md += table(["Date", "Time", "When", "What happened", "Repository", "Details", "Link"], rows)

    md += ["", "## Words used here", ""]
    md += table(["Word", "Meaning"], [
        ["Code change (commit)", "A saved set of edits to the software, with a short note."],
        ["Upload (push)", "Sending saved changes to GitHub. The time shown for code is the upload time."],
        ["Pull request (PR)", "A proposal to add changes to the main version."],
        ["Review", "A colleague checking a proposal before it is accepted."],
        ["Merge", "Accepting changes into another version of the software."],
    ])
    md += ["", "## How to read this report", "",
           "- It shows **when something reached GitHub**, not how many hours anyone worked.",
           "- Work that was not uploaded, and work outside GitHub (meetings, chat, testing), does not appear.",
           "- Code written outside hours but uploaded during hours is not counted. "
           "Code written during hours but uploaded later is.",
           "- Public holidays, leave, shift or flexible hours, and overtime approvals are not known to this report.",
           "- A code change written more than %d days before the period may be missed." % LOOKBACK_DAYS,
           "- Check it against attendance and approval records before any pay or HR decision. "
           "It is not a measure of performance."]
    if col.bot_events:
        md.append("- %s by automated accounts left out." % plural(col.bot_events, "activity", "activities"))
    return "\n".join(md) + "\n"


def main(argv=None):
    a = parse_args(argv)
    col = Collector(a)
    checked = []
    for repo in a.repos:
        print("Checking %s ..." % repo, file=sys.stderr)
        if col.repo(repo):
            checked.append(repo)
    if not checked:
        sys.exit("Error: no repository could be read.\n  " + "\n  ".join(col.warnings))
    path = a.output or "overtime-report_%s_%s.md" % (a.start, a.end)
    with open(path, "w", encoding="utf-8") as f:
        f.write(render(a, col, checked))
    off = sum(1 for e in col.events if e["slot"])
    print("Wrote %s: %d outside-hours activities, %d warnings" % (path, off, len(col.warnings)))
    return 2 if col.warnings else 0


if __name__ == "__main__":
    sys.exit(main())
