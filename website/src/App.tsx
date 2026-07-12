import type { ReactNode } from "react";

import { COIN_URL, CURRENT_REWARDS, X_URL } from "./site-config";

function Arrow() {
  return <span aria-hidden="true">↗</span>;
}

function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      {Array.from({ length: 10 }, (_, index) => <i key={index} />)}
    </span>
  );
}

function ExternalLink({ href, children, className = "" }: { href: string; children: ReactNode; className?: string }) {
  return (
    <a className={className} href={href} target="_blank" rel="noreferrer">
      {children} <Arrow />
    </a>
  );
}

function TokenLink({ compact = false }: { compact?: boolean }) {
  if (!COIN_URL) {
    return <span className={compact ? "nav-pill disabled" : "cta secondary disabled"}>Coin link soon</span>;
  }
  return <ExternalLink href={COIN_URL} className={compact ? "nav-pill" : "cta secondary"}>View mETF</ExternalLink>;
}

export function App() {
  return (
    <div className="site-shell">
      <header className="site-header">
        <div className="brand">
          <BrandMark />
          <span><strong>The Memes</strong><small>mETF</small></span>
        </div>
        <nav aria-label="Primary navigation">
          <ExternalLink href={X_URL} className="nav-link">X</ExternalLink>
          <TokenLink compact />
        </nav>
      </header>

      <main id="top">
        <section className="hero" aria-labelledby="hero-title">
          <div className="hero-copy">
            <h1 id="hero-title">One memecoin.<br /><span>Ten meme rewards.</span></h1>
            <p className="lede">
              Why pick one meme? Hold mETF. A trusted operator may use confirmed WETH it actually receives
              to buy the provisional ten, then push the purchased tokens directly to wallets pro rata using
              a finalized holder snapshot—no staking and no claim button.
            </p>
            <div className="hero-actions">
              <ExternalLink href={X_URL} className="cta primary">Follow on X</ExternalLink>
              <TokenLink />
            </div>
          </div>

          <div className="ecosystem-visual" aria-label="mETF connects one token to ten manager-selected meme rewards">
            <div className="orbit orbit-one" />
            <div className="orbit orbit-two" />
            <div className="metf-coin"><small>THE MEMES</small><strong>mETF</strong><span>ONE → TEN</span></div>
            {CURRENT_REWARDS.map((reward, index) => (
              <span className={`reward-node node-${index + 1}`} key={reward.symbol} aria-hidden="true">
                {reward.short}
              </span>
            ))}
          </div>
        </section>

        <section className="reward-rail" aria-label="Planned manager-selected reward set">
          <p>THE PLANNED TEN</p>
          <div className="rail-track" tabIndex={0} aria-label="Planned reward tokens; scroll horizontally">
            {CURRENT_REWARDS.map((reward, index) => (
              <span key={reward.symbol}><i>{String(index + 1).padStart(2, "0")}</i>{reward.symbol}</span>
            ))}
          </div>
          <small>Provisional manager selection · the set can change · rewards are not guaranteed</small>
        </section>

        <section className="statement">
          <p className="eyebrow">THE MEME ECOSYSTEM TOKEN</p>
          <h2>Stop choosing the next meme.<br /><span>Hold the ecosystem.</span></h2>
          <p>
            Actual confirmed WETH funds may be split across ten manager-selected meme rewards.
            If the trusted operator runs a round, only measured token outputs are pushed directly,
            pro rata according to a finalized holder snapshot.
          </p>
        </section>

        <section className="steps" aria-labelledby="how-title">
          <div className="section-heading">
            <p className="eyebrow">HOW IT WORKS</p>
            <h2 id="how-title">Simple on purpose.</h2>
          </div>
          <ol>
            <li><span>01</span><strong>Hold mETF</strong><p>mETF is planned as a normal externally launched memecoin on Robinhood Chain.</p></li>
            <li><span>02</span><strong>Operator may buy ten</strong><p>Actual confirmed WETH may be used to buy the provisional manager-selected reward set.</p></li>
            <li><span>03</span><strong>Rewards may arrive</strong><p>If a round runs, purchased tokens are pushed directly, pro rata using a finalized holder snapshot.</p></li>
          </ol>
        </section>

        <section className="no-friction">
          <p>NO STAKING</p><i />
          <p>NO CLAIM BUTTON</p><i />
          <p>NO PICKING TEN COINS</p>
        </section>

        <section className="final-cta">
          <BrandMark />
          <h2>One token.<br />The meme ecosystem.</h2>
          <div className="hero-actions">
            <ExternalLink href={X_URL} className="cta primary">Follow the launch</ExternalLink>
            <TokenLink />
          </div>
        </section>
      </main>

      <footer>
        <div><strong>The Memes</strong><span>Built for Robinhood Chain.</span></div>
        <div className="footer-links"><ExternalLink href={X_URL}>X</ExternalLink>{COIN_URL ? <ExternalLink href={COIN_URL}>mETF</ExternalLink> : <span>mETF · soon</span>}</div>
        <p>
          “The Memes ETF” is a memecoin name, not a regulated ETF. mETF has no backing, NAV
          or redemption right. The ten shown are provisional. Rewards are optional and not
          guaranteed; they may be delayed, stopped, zero, sent incorrectly or worthless. The
          trusted operator controls WETH funds, token selection, purchases, the finalized holder
          snapshot and payouts, and can delay, stop or misallocate funds and payouts. There is no
          promised frequency or automation. The system is externally unaudited. Total loss is possible.
        </p>
      </footer>
    </div>
  );
}
