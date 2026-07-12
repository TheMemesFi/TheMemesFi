# The Memes landing page

Minimal public launch page for **The Memes ETF (`mETF`)** on Robinhood Chain.
It explains the product in one pass and deliberately contains no wallet connection,
claim flow, trading widget, dashboard, API, or admin surface.

## Public story

- mETF is planned as one normal memecoin launched manually through an external platform.
- A trusted operator may use actual confirmed WETH funds to buy ten provisional,
  manager-selected meme tokens.
- Actual purchased token amounts may be pushed directly and pro rata using a finalized
  mETF-holder snapshot. There is no staking or claim flow.
- Rewards and timing are not guaranteed. The operator can delay, stop or misallocate
  funds and payouts. mETF has no backing, NAV or redemption right and is not a regulated ETF.
- The system is externally unaudited and total loss is possible.

## Links

Only two public destinations are supported:

```text
VITE_X_URL=https://x.com/TheMemesFi
VITE_COIN_URL=https://...   # leave unset until the official coin link is verified onchain
```

Invalid or non-HTTPS values are ignored. With no `VITE_COIN_URL`, the page visibly says
`Coin link soon` and does not render a fake link.

## Local checks

```bash
npm ci
npm test
npm run build
npm run test:e2e
```

`npm run dev` starts the local site. The Vercel deployment is a static Vite build with
no server functions and no runtime secrets.
