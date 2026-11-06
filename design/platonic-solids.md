# Platonic solids — the "collect the five" motif

A playful, non-competitive layer that connects a **solid** (the favor) to the five
**Platonic solids** (the shapes). There are exactly five, which is the whole appeal:
small enough to feel special and completable, not a grind.

## Guardrails (why it stays gentle)

- **Not a currency.** The app is strictly no-money; these are never tradeable, spendable,
  or tied to unlocking features. Purely cosmetic collectibles.
- **Not a leaderboard.** No ranking, no counts race, no pressure. The product exists to make
  *asking for help* feel low-stakes; anything competitive works against that.
- **Earned in any order.** Not a ladder — you might bid before you ever post, so you'd earn
  the cube before the octahedron. Face-count order is just the display narrative.

## The mapping (locked)

Ordered by face count. The scale reads bottom-to-top as *a deepening lean into the
ask-for-help ethos*: join → offer → ask → give → receive. Two "firsts" (offer, ask) sit
below two "completions" (give, receive); **asking outranks offering**, and **receiving
outranks giving** — being helped is the harder, more mission-central act, so it's the capstone.

| Solid | Faces | Earned when (first time) | User-facing copy |
|---|---|---|---|
| Tetrahedron | 4 | account created | you joined |
| Cube | 6 | first `Bid` placed | you offered to help |
| Octahedron | 8 | first `Solid` posted | you asked for help |
| Dodecahedron | 12 | first bid reaches `fulfilled` | you helped someone |
| Icosahedron | 20 | first ask reaches `resolved` | you were helped |

## How it's awarded

**Derived from existing data**, the same way profile history stats are — no badge table, nothing
to award prematurely or let drift:

- Tetrahedron — always lit once the account exists.
- Cube — a `Bid` exists with this user as bidder.
- Octahedron — a `Solid` exists with this user as asker.
- Dodecahedron — a `Bid` with `status = fulfilled` exists for this user.
- Icosahedron — a `Solid` with `status = resolved` exists with this user as asker.

## Surfacing (incremental)

1. A **"Your Collection" section on the profile** ("Solids" is overloaded — it's the favor too;
   "Platonic solids" lives in the subtitle where the word is unambiguous) — the five shapes,
   full-color when earned and greyscale otherwise, each labelled with what it represents. *[built]*
2. A **"tetrahedron moment"** at signup — a small welcome flourish. *[built]* Signup redirects
   once to `/welcome/`, and the page is shown **only that once** (a session flag set at signup
   is consumed on view; any later visit goes to the feed, since by then the member may hold
   other solids): the tetrahedron shown large and **still** (no animation, by choice),
   a first-name greeting, one line on the four still to collect ("four more", no counter or progress bar), a primary
   **Ask for a solid →** and a secondary **Browse the feed**; the copy points to the profile page
   (linked) as where the solids can be seen.
3. A gentle **toast** when a new solid is earned. *[planned]*

**Favicon.** The app's tab icon is a flat, two-tone tetrahedron (brand orange + blue, no
outlines) drawn for legibility at 16px (`static/favicon.svg`, with PNG and Apple touch icon
fallbacks); the detailed CC0 art blurs at that size. A variant with a red dot
(`favicon-unread.svg`) is swapped in while the user has unread notifications, driven by the
existing nav-bell poll, so a background tab shows there's something new.

Rendering uses **CC0 Platonic-solids artwork** from Wikimedia Commons (public domain —
`File:Platonic_Solids_Transparent.svg`), split into per-solid static SVGs at
`static/solids/<name>.svg`. Earned shapes show in full color; not-yet ones are greyscale +
faded (CSS `filter`). CC0 needs no attribution, but the source is noted here and in the icon partial.
