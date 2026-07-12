# The Memes landing-page design

## Direction

The page is intentionally closer to a sharp product poster than a crypto dashboard:
large editorial type, generous space, one ecosystem visual and almost no navigation.
The Index reference informs the decisive headline and calm first viewport, while the
composition, ten-node token system and blue/lime identity are original to The Memes.

## Visible hierarchy

1. Header: The Memes, X, and the future coin link.
2. Hero: `One memecoin. Ten meme rewards.` plus one sentence and the same two actions.
3. Ten-token rail: the provisional manager-selected launch set with an explicit variability warning.
4. Product statement: stop choosing one meme; hold the ecosystem.
5. Three steps: hold mETF, a trusted operator may use actual confirmed WETH to buy ten,
   and purchased tokens may be pushed directly pro rata from a finalized holder snapshot.
6. Friction strip: no staking, no claim button, no picking ten coins.
7. Final action and permanent risk disclosure.

There is no wallet connection, buy form, claim flow, chart, dashboard, fake live number,
roadmap, team section, testimonial, FAQ, voting, or admin UI.

## Design system

- Background: warm paper `#F3F1E9`; surfaces `#FBFAF6`; ink `#10110F`.
- Hero: clear Robinhood-blue field `#557EE8`; highlighter lime `#D9FF4F`.
- Typography: Helvetica/Inter/system sans, very large tight headlines, compact uppercase utility text.
- Geometry: one floating header, a circular mETF-to-ten visual, one open reward rail and one three-step surface.
- Motion: none required; smooth anchor scrolling is disabled for reduced-motion users.
- Breakpoints: two-column desktop, single-column tablet, compact single-column mobile at 620 px.

## Copy and safety

The headline is direct, but the page never calls mETF a backed index, promises value,
or guarantees a distribution. The footer always states that the ETF wording is only a
memecoin name; mETF has no backing, NAV or redemption right; rewards can be delayed,
stopped, zero, sent incorrectly or worthless; no external audit exists; and total loss
is possible. It also states that the trusted operator can delay, stop or misallocate funds
and payouts. The page must not say the token is launched before the real coin URL exists.

## Acceptance gates

- Exactly ten visible reward nodes and ten rail items.
- Only X links are external until `VITE_COIN_URL` is set.
- No wallet, form, button, API or claim controls.
- No horizontal page overflow at 1440×1100 or 390×844.
- Zero serious or critical Axe violations.
- Browser console has no relevant errors or warnings.
