# Design decisions

A log of the choices made while building the UI mockups, with the reasoning behind each — the "why" that isn't visible in the mockups themselves. Newest context at the bottom of each section. See `CLAUDE.md` for the domain model and `mockups/index.html` for the live flow map.

## Process & format

- **Plain static HTML/CSS mockups, no backend.** The spec asks for "UI snapshots before building." No language/framework/stack is chosen yet; the mockups are throwaway visualizations, not a foundation. Shared styling in `mockups/styles.css`.
- **The flow map (`mockups/index.html`) is the source of truth for navigation.** Every screen also carries a dashed *transition note* describing what happens next, so each page is self-documenting.
- **Flow-map structure:** 10 primary screens are numbered nodes; the 6 short confirmation/acknowledgment pages are shown as edges (arrow targets) and listed under "Interstitial screens," not promoted to peer nodes. Rationale: promoting every interstitial clutters the map and flattens the hierarchy. Total = 10 primary + 6 interstitial + the map itself = 17 files.

## Product / UX

- **Ask-first feed.** The post-signup landing screen leads with a prominent "What do you need a hand with, Jordan?" hero + "Ask for a solid" CTA; browsing other people's open solids is the secondary section below. Reason: the product's goal is to *normalize asking*, and a feed that opens with other people's asks quietly signals "your job is to help," under-normalizing asking.
- **No fake composer input in the hero.** An earlier version had a tappable text-box placeholder above the button. Removed because (a) a composer stacked above a button mimics the Twitter/Facebook *inline-post* pattern where the button posts immediately — increasing the "did this finalize?" ambiguity — and (b) a text box you can't type into is its own papercut. Concrete examples are conveyed by the "For example:" chips instead.
- **Button label "Ask for a solid →" kept (not "Start asking for a solid").** The two-step is already disambiguated: the destination's commit button is the distinctly-named "Post solid," and the "→" + chips signal continuation. "Ask for a solid" is also the product's signature normalize-asking phrase, repeated across nav/landing/feed.
- **"Filter" not "Apply"** for the feed's search/filter button — "Apply" next to a list of solids reads like applying for / bidding on one.

## Interaction patterns

- **Acknowledgment *after* create-style actions; confirmation *before* consequential ones.**
  - Acknowledgments (success pages): `solid-posted` (after posting an ask), `bid-placed` (after bidding), `solid-resolved` (after resolving). These reassure and explain "what happens next." Posting/resolving acknowledgments also lean into normalize-asking ("that's the hard part done").
  - Confirmations (before acting): `confirm-withdraw` (withdraw an ask), `confirm-reopen` (send back to open), `confirm-withdraw-bid` (retract a bid). These actions affect *other people* (releasing bidders or a chosen helper), so they need a "here's what this does" gate, not a post-hoc toast.
- **Resolving lands on a resolution acknowledgment, not a user profile.** (An earlier version wrongly linked the resolve button to a profile page.)
- **Messaging unlocks only after the asker chooses a bid** (solid is `in_progress`), never while `open`. Keeps open solids low-noise and makes the chosen-bid moment meaningful. The spec was silent on this; confirmed by the user.

## Copy & content

- **"Show up for someone," not "lend a hand."** The favor-agnostic framing from the spec ("show up for one another") is preferred over "need/lend a hand," which over-indexes on physical/manual tasks and reads oddly for favors like mock interviews or exam help. Feed hero = "What do you need?"; helper heading = "…or show up for someone else." "A hand" is kept only where a solid really is physical (e.g. "a hand moving a couch" in the landing examples list).
- **No hint of reciprocation / tit-for-tat.** Copy avoids implying the asker offers anything in return (removed "…and to grab you a coffee" from the airport-ride ask). Exchange of any kind — money or in-kind — runs against the no-money premise.
- **Gender-neutral system copy.** The profile has no gender/pronoun field, so any system-generated string referring to another user uses singular "they" or the person's name — never "he/she." Exception: free text written *by users themselves* (e.g. an asker calling their own dog "him") is their own content, not a system inference.
- **Fixed mockup cast — the end user is always Jordan Rivera (avatar "JR").** A given solid has exactly one owner. Jordan owns the dog walk / calculus prep / cookie bake; he only *bids* on others' solids (Mara's mock interview, Devin's airport ride, Priya's bookshelf/essay). Fixed an earlier inconsistency where the dog walk was both Mara's ask and Jordan's, making "You" read as Mara on some pages.

## Domain rules surfaced in the UI

- **Signup requires:** name, email, and both agreements — 18+ and "money will not change hands." Home area and LinkedIn URL are optional. (Wording clarified so "two agreements" isn't misread as "only two required fields.")
- **Solid state machine:** `open ⇄ in_progress` ("pick a bid" / "fell through"), `in_progress → resolved` ("mark resolved," records actual hours). `open` and `in_progress` can both → `withdrawn`. **`resolved` and `withdrawn` are terminal; a `resolved` solid can never be withdrawn or reopened.** (Fixed a flow-map diagram bug that had drawn a "withdraw" arrow from `open` to `resolved`.)
- **Resolve button reads "Resolve & log hours"** — no hardcoded hour count that could drift from the entered value.
- **Feed search is by distance/proximity and by size (max hours).** Distance and remoteness are treated as **independent** filter dimensions: the distance radius applies only to *in-person* solids, and a separate "Include remote solids" checkbox (on by default) controls whether remote (fulfillable-from-anywhere) asks appear. This removes the ambiguity of a combined dropdown where picking "10 miles" left the fate of out-of-radius-but-remote asks unclear. The distance dropdown options are "No in-person solids / 5 / 10 / 25 / 50 miles" (no "Any distance" — not useful); selecting **"No in-person solids"** with the remote box ticked yields a **remote-only** view.
- **The asker through-line is a single marquee solid: the dog walk (with Alex T.).** The primary happy path posts a dog walk, so the shared asker-action screens it flows through — `manage-bids` → `messages` → `resolve` → `solid-resolved` — depict that same dog walk (Alex chosen, ~2h in person). Fixed an earlier splice where the review-bids page was the dog walk but the conversation/resolution had drifted to a calculus-prep ask, so "choose Alex" on the dog walk opened a calculus chat. `my-solids` still shows Jordan's other asks (calculus in progress with **Taylor B.**, cookie bake resolved) to illustrate the other states. Two confirm screens are themed by which card can reach them: `confirm-reopen` depicts the **calculus prep** (reopen only exists on an in-progress ask, and the calculus card is the only one, so it's exclusive to that card), while `confirm-withdraw` stays the **dog walk** (reachable from both the open dog-walk card and the in-progress calculus card — a shared representative screen).
- **A solid is one continuous time block, not multiple sessions.** Copy avoids implying a solid spans several sittings (e.g. messaging arranges a single stretch, not "a session Tuesday and another before the exam"). Recurring/multi-session help would be separate solids.
