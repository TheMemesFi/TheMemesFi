import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { App } from "../src/App";
import { CURRENT_REWARDS, X_URL } from "../src/site-config";

describe("The Memes landing page", () => {
  it("renders the one-token, ten-reward story without app or wallet controls", () => {
    const html = renderToStaticMarkup(<App />);

    expect(html).toContain("One memecoin.");
    expect(html).toContain("Ten meme rewards.");
    expect(html).toContain("NO STAKING");
    expect(html).toContain("NO CLAIM BUTTON");
    expect(html).toContain("THE PLANNED TEN");
    expect(html).toContain("trusted operator");
    expect(html).toContain("confirmed WETH");
    expect(html).toContain("purchased tokens directly");
    expect(html).toContain("finalized holder snapshot");
    expect(html).toContain("Provisional manager selection");
    expect(html.match(/class="reward-node /g)).toHaveLength(10);
    for (const reward of CURRENT_REWARDS) expect(html).toContain(reward.symbol);

    const lower = html.toLowerCase();
    expect(html).not.toContain("Connect wallet");
    expect(html).not.toContain("Claim rewards");
    expect(html).not.toContain("dashboard");
    expect(lower).not.toContain("noxa");
    expect(lower).not.toContain("creator share");
    expect(lower).not.toContain("creator-side");
    expect(lower).not.toContain("merkle");
    expect(lower).not.toContain("root publisher");
    expect(lower).not.toContain("snapshot publisher");
    expect(lower).not.toContain("published reward rounds");
    expect(html).not.toContain("automatically");
    expect(html).not.toContain("THE CURRENT TEN");
  });

  it("exposes only the configured social destination while the coin link is unset", () => {
    const html = renderToStaticMarkup(<App />);
    const destinations = [...html.matchAll(/href="([^"]+)"/g)].map((match) => match[1]);

    expect(X_URL).toBe("https://x.com/TheMemesFi");
    expect(destinations).toHaveLength(4);
    expect(new Set(destinations)).toEqual(new Set([X_URL]));
    expect(html).toContain("Coin link soon");
    expect(html).not.toContain("View mETF");
    expect(html).not.toContain('href="#top"');
  });

  it("keeps the product limits visible", () => {
    const html = renderToStaticMarkup(<App />);

    expect(html).toContain("not a regulated ETF");
    expect(html).toContain("no backing, NAV");
    expect(html).toContain("no promised frequency or automation");
    expect(html).toContain("can delay, stop or misallocate funds and payouts");
    expect(html).toContain("externally unaudited");
    expect(html).toContain("Total loss is possible");
  });
});
