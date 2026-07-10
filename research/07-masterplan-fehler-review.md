# Fehler-Review des Masterplans + Schiedsrichter

> **HISTORISCHE ROHRECHERCHE (09.07.2026).** Enthält auch später verworfene Designs und ist keine aktuelle Produkt-, Rechts-, Korb- oder Launch-Anweisung. Verbindlich ist nur `MASTERPLAN.md`.

> Roh-Recherche aus der Session vom 09.07.2026 (Workflow `wpepd9xqi`). Destillat steht im MASTERPLAN.md.


### findings

--- Eintrag 1 ---
**title:** Hard price-floor claim ("nie unter Korbwert") is mathematically false — the arbitrage band equals round-trip slippage+fees, which blows out exactly in a panic
**section:** §2 Verkaufen — zwei Türen / Preis-Mechanik
**severity:** critical
**description:** The plan asserts Tür 2 (redeem) forces the market price to "nie nennenswert vom Korbwert abweichen" and "Nie unter Korbwert." Arbitrage only pins price to NAV within a band equal to the full round-trip cost: redeem gas + pool fees + slippage from selling the redeemed memecoins into their thin pools. That band is not small — with the plan's own liquidity cap satisfied at the limit (holdings = TWAL/4), dumping one full position into an xy=k pool realizes 20–33% below spot (verified: selling tokens worth 1/4 of pool value yields x/3 received vs x/2 spot = 33% haircut; with TWAL as one-sided depth, 20%). So mETF can trade persistently 10–30% below marked NAV before any arb fires. Worse, the mechanism is reflexive: each arb cycle sells underlying into the pools, pushing NAV itself down, so the "floor" is a floor relative to a collapsing reference — precisely the panic scenario the claim is marketed against. Fix: replace the absolute claim with "price is bounded within the redemption round-trip cost band, which widens with pool thinness and sell pressure," and quantify the band from actual pool depths. The same error appears in §2's "Token-Preis = Tresor-Inhalt. Eine Zahl, nicht zwei" — market price and NAV are definitionally two numbers coupled only within this cost band.
**lens:** math

--- Eintrag 2 ---
**title:** Genesis one-bundled-zap self-inflates the entry NAV and contradicts the plan's own chunked/randomized execution doctrine
**section:** §3 Startpreis & Launch-Mechanik
**severity:** critical
**description:** Two errors. (1) Self-inflation: marking NAV at post-trade pool prices means the genesis zap manufactures phantom gains. For xy=k, spending Δx ETH into a pool with ETH-side x yields tokens whose post-trade marked value is Δx·(x+Δx)/x > Δx, while their mid-price value is only Δx·x/(x+Δx). Verified numbers: at Δx/x = 25% (e.g., 500k$ genesis split into ~4 pools of ~1M$ depth), day-1 marked NAV = 125% of ETH deposited while mid-price value = 80% — the "Backing-Batterie" would show a fake +25% that reverses on any exit. This also falsifies "Start-Market-Cap = was das Genesis-Fenster einsammelt": at post-zap marks it is MORE than collected; at liquidation value it is LESS; it equals deposits only at execution-price marks, which the plan never specifies. (2) Internal contradiction: §5 Phase 1 mandates "Auktionen gestückelt + zeitlich randomisiert" because pre-announced trades are an MEV tax — yet genesis is ONE bundled zap at a publicly known time after a 72h window, the most front-runnable trade in the whole design. Snipers buy the underlying coins ahead of it and sell into the zap; the Dynamic-Fee sniper hook protects only the mETF/ETH pool, not these underlying purchases, so "Kein Presale, kein Sniping" is wrong for the leg that matters. Fix: TWAP the genesis execution over many blocks/hours and mark entry NAV at execution prices, not post-trade spot.
**lens:** math

--- Eintrag 3 ---
**title:** Exit-liquidity rule "Gewicht ≤ TWAL/4" is unit-inconsistent, does not deliver loss-free exit, and is never cross-checked against the genesis raise target
**section:** §2 Woher kommt die Exit-Liquidität?
**severity:** critical
**description:** Three problems. (1) Units: "Gewicht" is a dimensionless portfolio fraction; TWAL/4 is a dollar liquidity depth. A fraction cannot be ≤ a dollar amount. The intended constraint must be "Dollar-Holdings des Vaults in Coin i ≤ TWAL_i/4" — which is a cap on absolute NAV, not on weights, and it binds harder as the vault grows. (2) Even the corrected rule doesn't support the claim "Kein eigener großer Topf nötig": at the cap, fully unwinding one position into its pool realizes 20–33% below spot (constant-product math above), before fees and before any concurrent panic sellers — so pool liquidity provides exits, but at a haircut the plan never quantifies while marketing frictionless redemption. (3) The rule implies max vault NAV ≈ Σ TWAL_i/4 over 4–5 coins, yet the plan targets a 50k–500k$ genesis without ever checking whether week-old pools on Chain 4663 (especially freshly bridged DOGE/PEPE/SHIB, whose pools may not exist at all) have the ≥4× depth per coin this requires. At 25% weights, a 500k$ vault needs ≥500k$ TWAL in EVERY basket pool. This consistency check is absent.
**lens:** math

--- Eintrag 4 ---
**title:** "Deckung: 100,37% — steigt" is an incoherent metric: backing of a NAV-defined redeemable token is 100% by definition
**section:** §9 Website & Produkt (Backing-Batterie) / §2 Preis-Motoren
**severity:** major
**description:** mETF has no par value: a token is defined as a pro-rata claim on the vault, so what a token redeems for IS the vault content — coverage is identically 100% at all times, and a number like 100.37% has no referent. The two candidate definitions both break: (a) vault value / market cap — this exceeds 100% only when mETF trades at a DISCOUNT to NAV, so "100,37% — steigt" would literally advertise a widening discount as a feature; (b) coins-per-token vs. genesis coins-per-token — that is an index divisor drifting up from fee accretion, not "Deckung," and calling it coverage misleads (coverage of what liability?). It also contradicts §1's invariant "100% gedeckt": if the metric can read >100%, the same metric can read <100%, destroying the headline guarantee. The underlying fee mechanic (§2 motor 4, §4 FeeHook "Korb nachkaufen ohne Mint") is fine — it raises NAV per token, i.e., the price — but it does not create super-collateralization. Fix: display "Coins pro Token seit Start: +0,37%" (accretion), never "Deckung >100%".
**lens:** math

--- Eintrag 5 ---
**title:** 100x thesis is arithmetically inconsistent with the Phase-0 basket: bridged majors don't track the Robinhood-chain meme market
**section:** §2 Preis-Mechanik (100x-These) vs. §5 Phase 0
**severity:** major
**description:** The claim "mETF macht 100x, wenn der Meme-Markt der Chain 100x macht" requires the basket to be composed of chain-native memes. But Phase 0 fixes the basket as CASHCAT + bridged DOGE/PEPE/SHIB, whose prices are set by global markets on their home chains and are essentially independent of Robinhood-chain meme growth. With ~25% CASHCAT / 75% bridged majors, a 100x of the chain's native meme market yields roughly 0.25·100 + 0.75·1 ≈ 26x for the index — a 4x overstatement of the flagship thesis under its own scenario. The gap widens further in Phase 1: much of any meme market's 100x comes from coins that don't exist yet, and the plan's own anti-manipulation patches (months-long ramp-in to full weight, turnover caps, hysteresis) structurally underweight exactly those new winners. The 110M$→11B$ scenario should be restated per-component: only the chain-native sleeve carries the 100x beta.
**lens:** math

--- Eintrag 6 ---
**title:** Phase-0 basket of freshly bridged majors violates the plan's own liquidity rule and its own "Liquiditätsleichen" doctrine
**section:** §5 Phase 0 vs. §6 Multi-Chain
**severity:** major
**description:** §6 documents that wrapped/bridged memes on foreign chains are liquidity-dead (BONK on Ethereum: ~$132k total) and rules out "doppelt gewrappte Liquiditätsleichen" — yet Phase 0 builds 3 of 4 basket slots from singly-bridged DOGE/PEPE/SHIB on a chain that is 8 days old, where §8 itself says only "5 plain Memecoins" exist and no bridged-major pools are mentioned. At launch, TWAL for bridged DOGE/PEPE/SHIB on Chain 4663 is ≈ 0, so the plan's own rule (Holdings ≤ TWAL/4) forces their weight to ≈ 0 — the Phase-0 basket is inadmissible under the plan's own constraint unless the project itself seeds those pools, which reintroduces exactly the "eigener großer Topf" of exit liquidity that §2 claims is unnecessary. Additionally, on-chain prices of these thin local pools (which define the vault's NAV marks) would be set by tiny pools arbitraged against mainnet with bridge latency, making NAV marks manipulable. The plan never reconciles this: either the basket is CASHCAT-dominated (see next finding) or the liquidity rule is broken on day 1.
**lens:** math

--- Eintrag 7 ---
**title:** "Vault mintet mETF im Wert von exakt 100 €" contradicts the plan's own cost-transparency rule
**section:** §2 Kaufen (Beispiel 100 €)
**severity:** minor
**description:** After the zap, the coins delivered to the vault cost 100€ but are worth less than 100€ at mid-price (pool fees + price impact; e.g., 0.9–0.98× depending on size/depth) and spuriously more at post-trade marks. Minting "exactly 100€" of mETF is therefore impossible under consistent marking: either the buyer receives shares worth less than 100€ (honest, matches §2's own rule "alle Kosten als EINE Zahl vor dem Kauf zeigen") or existing holders are diluted to make the newcomer whole. The two statements — "exakt 100 €" and "Slippage+Fees als eine Zahl zeigen" — cannot both be true. State the mechanic as: mint = value of delivered coins at execution ≈ 100€ minus the disclosed cost number.
**lens:** math

--- Eintrag 8 ---
**title:** Price motor (2) counts buyers' own slippage as a holder gain — transient, symmetric, and capped by the plan's own buy-size limits
**section:** §2 Preis-Mechanik (4 Preis-Motoren)
**severity:** minor
**description:** Motor (2) "neue Käufer schieben Geld in die Memes" is the mark-to-market uplift on existing holdings caused by new buyers' price impact in thin pools. That uplift is funded by the new buyer's slippage (a transfer, not value creation), is unrealized, and reverses one-for-one when equivalent size exits — the plan even concedes "Verkaufsdruck: spiegelbildlich," which makes motor (2) a zero-expectation flow effect, not a structural motor alongside (1), (3), (4). It is also self-limiting by design: §2's honesty rule caps buy sizes precisely to suppress this price impact. Listing it as one of four price motors double-counts flow noise as fundamentals; only (1) market beta, (3) rotation alpha (if the backtest survives), and (4) fee accretion are non-circular.
**lens:** math

--- Eintrag 9 ---
**title:** Market-size figures are internally inconsistent: CASHCAT peak ≈ entire current market, hollowing out the Rug-Diversifikation math
**section:** §4 Robinhood Chain / §2 100x-These / §2 Ehrlichkeits-Regeln
**severity:** minor
**description:** §4 states CASHCAT peaked at ~$110M and §2 states today's TOTAL chain meme market is ~$110M. Both can only hold if CASHCAT retraced substantially AND still constitutes the overwhelming majority of the market, or one figure is wrong. Either way, the implied concentration undercuts the quantitative story told elsewhere: a "5-coin Rug-Diversifikation" where one coin is ~most of the investable native market (and the other slots are illiquid bridges, see above) provides almost no idiosyncratic-rug protection in dollar-weighted terms — if CASHCAT rugs, the native sleeve of the index goes with it. The plan should state current (not peak) per-coin mcap and pool depth for every Phase-0 candidate and recompute what fraction of NAV a single rug actually takes out; with plausible numbers it is far above the 1/5 ≈ 20% the "5 coins" framing suggests.
**lens:** math

--- Eintrag 10 ---
**title:** Marketing sells an 'automatically managed basket of the hottest memecoins' — Phase 0 ships a static basket with no rotation
**section:** §1 Konzept / §2 Preis-Motoren / §5 Phase 0 / §9 Website
**severity:** critical
**description:** §1 promises: 'ein echter, automatisch verwalteter Korb der heißesten Memecoins' and §2 lists as price motor '(3) Rotation hält Gewinner'. §9 builds the whole content machine on rotation: '"Sunday Cut" — jede Rotation als Auto-Karte: "Algorithmus FEUERT $X ... BEFÖRDERT $Y."'. But §5 states the launch product is the opposite: 'Phase 0 (Launch): FESTER Korb ... Keine Rotation.' — and Phase 1 requires '~12+ echten Kandidaten' while §8 admits 'Stand 09.07. nur 5 plain Memecoins dort'. So at launch there is no automatic management, no weekly firing/promoting, and one of the four advertised price motors does not exist — for an indefinite period, since the candidate universe is less than half the Phase-1 threshold. The basket also isn't 'die heißesten Memecoins' but old bridged majors (DOGE, PEPE, SHIB). Fix: rewrite §1/§9 copy to describe Phase 0 truthfully ('fester Korb, kuratiert, Rotation kommt in Phase 1'), park 'Sunday Cut' until Phase 1, and drop motor (3) from launch marketing — otherwise the plan violates its own 'Ehrlichkeits-Regeln'.
**lens:** consistency

--- Eintrag 11 ---
**title:** 'Nie unter Korbwert / jederzeit einlösbar / Eine Zahl, nicht zwei' is broken by the plan's own quarantine-freeze and dead-coin redeem mechanics
**section:** §1+§2 Kernmechanik vs §4 BasketVault / §5 Quarantäne
**severity:** critical
**description:** §2 claims: 'Tür 2 erzwingt via Arbitrage, dass der Marktpreis nie nennenswert vom Korbwert abweicht (kein Panik-Abschlag)', 'Nie unter Korbwert', and 'Token-Preis = Tresor-Inhalt. Eine Zahl, nicht zwei ... Einen dritten Fall gibt es nicht.' §1 adds 'jederzeit einlösbar'. But §4 specifies exactly the third case: 'Quarantäne-Modul (Käufe einfrieren ≠ Zwangsverkauf); pro-Coin try/catch beim Redeem (ein toter Coin darf nicht alle blockieren)' and §5 allows 'Wind-down nur bei harten Security-Breaches'. If a constituent rugs or becomes a honeypot, the vault still 'contains' it at a stale/fictitious price: redeemers either receive an unsellable token (real value < reported Korbwert) or the try/catch skips it (they receive less than pro-rata while burning full shares). In both cases the market price rationally trades BELOW the displayed basket value — the arbitrage floor fails precisely in the scenario the quarantine module exists for. The Ehrlichkeits-Regeln cover market risk ('es kann fallen') but not this broken-constituent discount. Fix: qualify the floor claim ('Preis ≈ Wert der verkaufbaren Korb-Coins'), define how quarantined/dead coins are marked in NAV (e.g. at zero) and how redeem compensates, and drop 'Einen dritten Fall gibt es nicht.'
**lens:** consistency

--- Eintrag 12 ---
**title:** Legal thesis 'KEINE Verwaltung, statischer Wrapper, 1:1' is contradicted by Phase 0's own fee-reinvestment, buyback&burn, quarantine and wind-down powers
**section:** §7 Recht vs §2/§4/§5 Mechanik
**severity:** critical
**description:** §7 rests the entire CISA/KAG defense on: 'Das Argument ist "KEINE Verwaltung" (statischer Wrapper, 1:1 Mint/Redeem) → Phase 0 (fester Korb) ist auch rechtlich die beste Startform.' But Phase 0 as specced is not a static 1:1 wrapper: §2 motor (4) 'Gebühren kaufen laufend mehr Coins pro Token (Deckung wächst — "thesaurierend")'; §4 FeeHook 'unter NAV → Buyback&Burn ... über NAV → Korb nachkaufen ohne Mint'; §4/§5 a quarantine module and 'Wind-down ... bei harten Security-Breaches' (discretionary liquidation); §7 itself: 'Gebühren wachsen in die Deckung.' Collecting fees and reinvesting them for the collective account of holders, plus discretionary freeze/wind-down decisions, is exactly 'Verwaltung für Rechnung der Holder' — the plan even uses the Swiss fund-law term 'thesaurierend' (accumulating) while claiming 'kein Fonds'. The plan notices that rotation strengthens the Verwaltungs-These ('Vollautomatische Rotation = Verwaltungs-These wird stärker') but never notices its own Phase-0 fee machinery does the same. Also, 'Keine Cash-Ausschüttungen (Dividende = Fonds-Beweis)' is a false safe harbor — accumulation vs distribution is a fund share class, not a fund/non-fund distinction. Fix: either strip fee-reinvestment/buyback from v1 (fees to a separate operator treasury) to make the wrapper genuinely static, or put the fee-reinvestment design explicitly into the FINMA-Unterstellungsanfrage instead of assuming Phase 0 is 'die beste Startform'.
**lens:** consistency

--- Eintrag 13 ---
**title:** 'Oracle-frei' story vs a v1 FeeHook whose fee switch requires on-chain NAV — and §4 contradicts its own v1/v2 boundary
**section:** §5 Kern-Bausteine vs §4 FeeHook / v2-Kandidaten / §9 Backing-Batterie
**severity:** major
**description:** §5 lists as a surviving pillar 'In-Kind-Redeem als Oracle-frei', and the whole security argument leans on not trusting price feeds. But the v1 FeeHook in §4 is NAV-conditional: 'Fee-Schalter: unter NAV → Buyback&Burn (schließt Discount), über NAV → Korb nachkaufen ohne Mint' — to branch on 'unter/über NAV' the hook must compute NAV on-chain, i.e. needs a price source for every constituent (including freshly bridged coins with thin, manipulable pools). §4 then defers exactly this capability to v2: 'v2-Kandidaten (NACH Audit): NAV-abhängige asymmetrische Fees ("Pool kennt seinen eigenen Wert")' — citing the 'Bunni-Exploit-Klasse — $8,4M-Hack' as the reason to wait. So the v1 FeeHook already contains the NAV-dependency that §4 itself classifies as post-audit v2 risk, and it carries the same oracle-manipulation surface the Bunni warning is about. The §9 'Backing-Batterie ("Deckung: 100,37 %")' likewise needs NAV. Fix: either move the Fee-Schalter to v2 alongside the other NAV features (v1 fees flow unconditionally into the basket), or specify the NAV source (TWAPs per constituent, staleness rules, manipulation bounds) and retire the blanket 'Oracle-frei' claim.
**lens:** consistency

--- Eintrag 14 ---
**title:** Build-Prio #1 (Robinhood Connect card flow) serves only users the legal section requires you to geo-fence; German marketing copy violates the plan's own no-German-marketing rule
**section:** §9 Website vs §4 Chain-Fakten vs §7 Recht
**severity:** major
**description:** §9: 'Build-Prio #1 fürs Funnel: Robinhood Connect SDK einbetten (Karte→ETH→Auto-Zap in einem Screen) ... Ohne das: Degen-Produkt mit Normie-Werbung.' But §4 states the onramp is 'Fiat-Onramp "Robinhood Connect" — effektiv US', and §7 mandates 'US geo-fencen.' The number-one build item is a funnel whose only addressable users must be blocked. The same collision hits the growth thesis: §2 argues '100x, wenn der Meme-Markt der Chain 100x macht ... Robinhood hat 25 Mio.+ Kunden', yet §4 admits 'Robinhood Chain ist NICHT mit der Robinhood-Broker-App verbunden' and those (mostly US) customers are geo-fenced anyway. Separately, §7 rules 'Kein deutschsprachiges EU-Marketing ... BaFin wertet deutsche Inhalte als Targeting', while §9's flagship headline is written in German: '"Die Top-Memecoins. Ein Token. Null Recherche."' — and §9 concedes the home market has no easy path either ('Robinhood Europe gibt's NICHT in der Schweiz; CH-Nutzer kommen via Coinbase-Pfad'), while §4 notes 'Kein CEX bietet direkten Withdrawal zur Chain', making the CH path multi-step and killing 'ein Token, ein Klick'. Fix: pick the actual addressable audience (non-US, non-EU, English copy), re-rank the build list around the onramp that audience can use (LI.FI/Relay bridge widget, not Robinhood Connect), and rewrite the 25M-Kunden thesis or mark it as blocked.
**lens:** consistency

--- Eintrag 15 ---
**title:** Phase-0 basket of bridged DOGE/PEPE/SHIB violates the plan's own 'Niemals doppelt gewrappte Liquiditätsleichen' rule and collapses the exit-liquidity story
**section:** §5 Phase 0 vs §6 Multi-Chain vs §2 Exit-Liquidität
**severity:** major
**description:** §5 sets the launch basket: 'FESTER Korb aus zweifelsfrei Echten: CASHCAT + gebridgte Majors (DOGE, PEPE, SHIB).' §6 forbids exactly this pattern: 'Wrapped-Solana-Memes auf EVM sind tot (BONK auf Ethereum: ~$132k Liquidität gesamt) → unbrauchbar für 100%-Backing' and 'Niemals: doppelt gewrappte Liquiditätsleichen.' DOGE has no native ERC-20 — any 'DOGE' bridged from Ethereum to chain 4663 is a wrap of a wrap, the literal forbidden category. And freshly bridged PEPE/SHIB on an 8-day-old chain have ~zero local pool depth, so §2's exit-liquidity mechanism — 'Aus den Liquiditätspools der Korb-Coins selbst ... Kein eigener großer Topf nötig' plus 'Kein Coin darf mehr Gewicht im Korb haben, als sein Pool an Tiefe hat (Gewicht ≤ TWAL/4)' — forces their weights toward zero, leaving a de-facto CASHCAT single-coin wrapper (§4 notes CASHCAT ~$110M peak vs §2's '~110 Mio. $ Gesamt-Meme-Markt' — CASHCAT IS the market). That guts the core pitch 'Rug-Diversifikation — verhindert, dass DEIN Meme auf null geht, während die anderen laufen.' Fix: either budget for seeding deep bridged-major pools (contradicting 'kein eigener großer Topf nötig' — say so and cost it) or acknowledge Phase 0 cannot honestly claim diversification and redesign the launch basket/claims.
**lens:** consistency

--- Eintrag 16 ---
**title:** The 'decisive' kill-criterion backtest tests a rotation strategy that Phase 0 doesn't ship — and can't be run on 8 days of chain history anyway
**section:** §9 Backtest vs §5 Phase 0 vs §4/§8 Chain-Fakten / §11 Build-Reihenfolge
**severity:** major
**description:** §9: 'Der entscheidende Test vor Launch: Backtest rotierender Korb vs. ETH halten vs. Trending-Coin kaufen. ... Verliert er → Kill-Kriterium.' But §5 says the launch product has 'Keine Rotation' — the go/no-go test validates a strategy that ships (at earliest) in Phase 1, while the static Phase-0 basket that actually launches is never tested against 'Warum nicht einfach ETH?'. Worse, the data for the relevant backtest doesn't exist: §4 'Mainnet live seit 1. Juli 2026' (8 days of history), §8 'nur 5 plain Memecoins dort', and §5's own signal needs '3-Wochen-Lookback' — not one rotation decision is computable on the real universe. A backtest on other chains' memecoins wouldn't validate this basket or this chain. Additionally §11 sequences the kill criterion as step 4, AFTER Foundry project, Vault, Router, FeeHook and fork tests (steps 1–3) — most build cost is sunk before the test that can kill the project runs. Fix: define what the Phase-0 kill criterion actually is (static CASHCAT-heavy basket vs ETH), state which market's data proxies the backtest and why that transfers, and move it to step 1 of the build order.
**lens:** consistency

--- Eintrag 17 ---
**title:** Genesis executes ONE bundled 50k–500k$ zap into pools the plan itself calls too thin for uncapped buys
**section:** §3 Launch-Mechanik vs §2 Ehrlichkeits-Regeln / TWAL-Regel
**severity:** major
**description:** §3: 'Am Ende: EIN gebündelter Zap kauft den Korb, alle bekommen mETF zum selben Kurs' with 'Start-Market-Cap = was das Genesis-Fenster einsammelt (realistisch 50k–500k $)'. §2 mandates the opposite treatment for exactly these pools: 'Kaufgrößen anfangs deckeln (dünne Pools)' and 'Gewicht ≤ TWAL/4'. A single six-figure market buy into thin memecoin pools produces massive slippage: every Genesis participant's NAV is instantly well below their ETH paid in — 'zum selben Kurs' is true but that Kurs is post-slippage, which contradicts both the fairness framing and the honesty rule 'Alle Kosten (Slippage + Fees) als EINE Zahl vor dem Kauf zeigen' (Genesis contributors commit ETH before the slippage is knowable). §3 also claims 'Vault startet leer und füllt sich selbst — kein Kapital nötig' while ignoring this implicit cost borne by depositors. Fix: TWAP the Genesis deployment (stückeln über Stunden/Tage, consistent with §5's 'Auktionen gestückelt + zeitlich randomisiert'), cap Genesis size relative to measured pool depth, and disclose expected Genesis slippage in the window UI.
**lens:** consistency

--- Eintrag 18 ---
**title:** 'Backing-Batterie: Deckung 100,37 % — steigt' is incoherent with 'Token-Preis = Tresor-Inhalt. Eine Zahl, nicht zwei' and the arbitrage peg
**section:** §9 Website vs §2 Kernmechanik
**severity:** minor
**description:** §9's flagship trust widget shows 'Deckung: 100,37 % — steigt'. A coverage percentage needs two numbers (vault value vs some reference), but §2 insists there is only one: 'Token-Preis = Tresor-Inhalt. Eine Zahl, nicht zwei.' If the reference is the market price, then §2's arbitrage claim ('Marktpreis nie nennenswert vom Korbwert abweicht') pins the ratio at ~100% permanently — it cannot 'steigen'; fee accrual raises NAV per token and the market price rises with it, leaving the ratio flat. A steadily rising >100% figure only makes sense against a fixed notional par value, which the plan explicitly says doesn't exist ('kein frei gewählter Launch-Preis'). Fix: replace the percentage with the metric that actually grows — coins per token indexed to Genesis (e.g. 'Korb-Coins pro mETF: +0,37 % seit Start') — or define the reference value explicitly.
**lens:** consistency

--- Eintrag 19 ---
**title:** Sniper-decay-tax and 'Bid-Wall' contradict the plan's own claim that NAV-elastic supply makes sniping and premiums impossible
**section:** §3 Sniper-Schutz / §4 FeeHook vs §2+§3 Preis-Mechanik
**severity:** minor
**description:** §3 claims the launch design already eliminates sniping: 'Kein Presale, kein Sniping' and 'kein frei gewählter "Launch-Preis" ... NAV ab Sekunde 1'; §2 adds that any premium is self-erasing: 'Aufschlag über Korbwert wird wegarbitriert' (elastic supply — anyone can mint at NAV). Yet §3/§4 build a 'Sniper-Schutz: Dynamic-Fee-Hook mit Decay-Tax in den ersten ~100 Sekunden ... Einnahmen → Bid-Wall.' Decay taxes protect fixed-supply bonding-curve launches where early buyers front-run a price ramp; with mint-at-NAV there is no ramp to snipe, and a 'Bid-Wall' below NAV duplicates what Tür 2 (redeem at NAV) already provides for free. Since §4 warns 'Hooks sind pro Pool unveränderlich!', shipping this borrowed, purposeless mechanism adds permanent audit surface for zero benefit. Fix: either justify what the decay tax defends against under NAV-mint (e.g. seed-pool imbalance in the first blocks before arbitrage capital exists — then say that), or cut it from v1 scope.
**lens:** consistency

--- Eintrag 20 ---
**title:** Der eigene Pitch gesteht 'Verwaltung' — und zerstört damit die zentrale Rechtsverteidigung
**section:** §1 Konzept / §4 FeeHook / §7 Recht / §9 Sunday Cut
**severity:** critical
**description:** §7 baut die gesamte CISA/KAG-Verteidigung auf dem Argument 'KEINE Verwaltung (statischer Wrapper, 1:1 Mint/Redeem)'. Aber §1 bewirbt wörtlich einen 'echten, automatisch VERWALTETEN Korb' — ein Regulator zitiert diesen Satz als Selbstbezichtigung. Verschärfend: (a) Der FeeHook (§4, v1-Scope, also schon in Phase 0) nutzt Gebühren aktiv für Buyback&Burn unter NAV und Korb-Nachkäufe über NAV — das ist Kursstabilisierung und Reinvestition für Rechnung der Holder, kein statischer Wrapper; (b) §2 nennt das Produkt 'thesaurierend' — ein regulierter Fonds-Terminus; (c) §7 sagt 'Kein Management-Fee in v1' und impliziert damit dokumentiert eine geplante Management-Fee in v2; (d) die 'Sunday Cut'-Maschine (§9) inszeniert wöchentlich öffentlich, dass ein 'Algorithmus FEUERT und BEFÖRDERT' — Marketing, das aktives Portfoliomanagement zelebriert; (e) der Quarantäne-Wind-down (§5) ist eine diskretionäre Zwangsverkaufs-Entscheidung. Fix: Marketing-Sprache konsequent auf 'statischer Korb, du hältst die Coins selbst' umstellen, Fee-Switch aus Phase 0 streichen oder Fees an niemanden akkumulieren, 'thesaurierend' und 'verwaltet' aus allen Texten entfernen, v2-Fee-Andeutung streichen.
**lens:** promises

--- Eintrag 21 ---
**title:** '100 % gedeckt, jederzeit einlösbar' kollidiert mit Quarantäne-Freeze, try/catch-Teilredeem, Circuit Breaker und Sequencer-Pause
**section:** §1 Konzept / §2 Kernmechanik / §4 Contracts / §5 Phase 1
**severity:** critical
**description:** Das Versprechen 'jederzeit einlösbar' (§1) wird vom eigenen Design mehrfach gebrochen, ohne dass der Plan die Lücke adressiert: (a) der pro-Coin try/catch beim Redeem (§4) bedeutet, dass bei einem toten/eingefrorenen Coin der Einlöser nur einen Teilkorb erhält — der Plan sagt nirgends, was mit dem Wertanteil des übersprungenen Coins passiert (verfällt er, wird er gutgeschrieben?), d. h. 'jederzeit einlösbar' wird stillschweigend zu 'jederzeit teilweise einlösbar'; (b) der Circuit Breaker 'ab Tag 1' (§4) kann per Definition Handel/Redeem anhalten; (c) §5 sieht 'Sequencer-Gap-Pause' und 'Quarantäne nur mit Persistenz-Fenstern' vor. Zusätzlich ist 'WIR können dein Geld nicht verlieren' (§2) eine falsche Absolutaussage: der Plan zitiert selbst den Bunni-Hack ($8,4M trotz 2 Audits) als einschlägige Exploit-Klasse — ein Vault-Exploit verliert exakt das Geld der Holder. Fix: Einlösbarkeits-Claim qualifizieren ('einlösbar außer bei Sicherheits-Pause, dann X'), Teilredeem-Semantik spezifizieren und offenlegen, 'können dein Geld nicht verlieren' durch 'kein Zugriff durch uns / non-custodial' ersetzen.
**lens:** promises

--- Eintrag 22 ---
**title:** Phase-0-Korb (gebridgter DOGE) verstößt gegen das eigene 'Niemals doppelt gewrappt'-Verbot und die Liquiditätsregel
**section:** §5 Phase 0 / §6 Multi-Chain / §2 Exit-Liquidität
**severity:** critical
**description:** §6 verbietet kategorisch 'doppelt gewrappte Liquiditätsleichen' und custodial Zutaten (Kritik an SoSoValue/Cobo/Ceffu) und belegt mit BONK-auf-Ethereum (~$132k Liquidität), dass gewrappte Fremd-Chain-Memes für 100%-Backing 'unbrauchbar' sind. Aber der Phase-0-Korb (§5) besteht aus 'gebridgten Majors (DOGE, PEPE, SHIB)': DOGE existiert auf Ethereum überhaupt nur als custodial gewrapptes Token — über die kanonische Bridge nach 4663 gebracht ist es exakt die verbotene Doppel-Wrap-Leiche mit Verwahrer-Gegenparteirisiko, und seine Pool-Tiefe auf einer eine Woche alten Chain wird die eigene Regel 'Gewicht ≤ TWAL/4' (§2) nie erfüllen. Damit ist weder '100 % gedeckt' (Backing enthält ein Verwahrer-IOU) noch die Exit-Liquiditäts-These ('aus den Pools der Korb-Coins selbst') für diese Positionen haltbar. Fix: DOGE aus Phase 0 streichen (oder nur nativ ge-bridgte ERC-20 wie PEPE/SHIB nach bestandenem Liquiditäts- UND Custody-Check), Phase-0-Korb explizit gegen die §6-Verbotsliste prüfen.
**lens:** promises

--- Eintrag 23 ---
**title:** Build-Prio #1 (Robinhood Connect) targetiert die Jurisdiktion, die laut Rechtsteil geo-gefenced werden MUSS
**section:** §9 Website / §4 Chain-Fakten / §7 Recht
**severity:** major
**description:** §7 verlangt: US geo-fencen, kein deutschsprachiges EU-Marketing (BaFin wertet deutsche Inhalte als Targeting). §4 stellt fest, dass Robinhood Connect als Fiat-Onramp 'effektiv US' ist. Trotzdem erklärt §9 die Einbettung des Robinhood-Connect-SDK zur 'Build-Prio #1 fürs Funnel' — der wichtigste Kaufkanal bedient damit primär genau die Nutzer, die ausgeschlossen werden müssen, und §9 räumt zugleich ein, dass CH-Nutzer ihn gar nicht nutzen können ('Robinhood Europe gibt's NICHT in der Schweiz'). Parallel ist die gesamte Website-Copy (§9) auf Deutsch geplant ('Mit Karte kaufen', 'Null Recherche') — bei deutschem Content plus Karten-Onramp wird die Geoblocking-Verteidigung dünn. Fix: Funnel-Strategie und Rechtsstrategie in Einklang bringen — entweder Connect streichen/nur für erlaubte Länder aktivieren, oder das Zielpublikum ehrlich definieren; Website-Sprachversion und Geoblocking-Architektur als eigene offene Entscheidung in §10 aufnehmen.
**lens:** promises

--- Eintrag 24 ---
**title:** Namens-Risiko dokumentiert, aber das gesamte Dokument brandet weiter auf 'mETF'/'Meme ETF'
**section:** §7 Recht / §8 Name / §10 Entscheidungen / Titel
**severity:** major
**description:** §7 stuft 'Meme ETF' als Marketing-Copy als 'klar problematisch' ein (Art. 12 KAG, Busse bis 500k CHF) und den Ticker als 'ungeklärtes Terrain' — dennoch heißt das Dokument 'mETF — Masterplan', §1/§9 beschreiben das Produkt durchgehend ETF-artig, und §10 hält fest, dass der Founder 'Meme ETF' will. Ein dokumentiertes 'wir wussten es und haben es trotzdem getan' ist vor FINMA der schlimmste Fall — dieses Masterplan-Dokument selbst wäre Beweismittel. Der vorgeschlagene Backronym-Kompromiss verschärft das sogar: eine on-chain `disclaimer()`-Funktion mit dem Witz 'This is not an ETF. This is eight dogs in a trenchcoat' belegt Vorsatz und macht den Disclaimer unernst — Disclaimer, die als Gag formuliert sind, schützen nicht. Fix: Namensentscheidung VOR weiterem Branding treffen (Anwaltstermin ist im Plan, aber nachgelagert); falls mETF bleibt, Gag-Disclaimer streichen und ernsthafte Disclaimer verwenden; Arbeitstitel des Dokuments neutralisieren.
**lens:** promises

--- Eintrag 25 ---
**title:** 'Mintet exakt 100 €' und 'NAV ab Sekunde 1' ignorieren Slippage — Widerspruch zur eigenen Kosten-Transparenz-Regel
**section:** §2 Kaufen / §3 Genesis-Fenster
**severity:** major
**description:** §2 behauptet, der Vault minte mETF 'im Wert von exakt 100 €', und §3 behauptet 'Startpreis = eingezahlter Wert / Token-Anzahl (NAV ab Sekunde 1)'. Beides ist mechanisch falsch: der Zap kauft in dünnen Pools mit Slippage und Fees, der Vault erhält also Coins im Wert von <100 €. Besonders krass beim Genesis-Fenster: 'EIN gebündelter Zap' von 50k–500k $ in Pools einer einwöchigen Chain widerspricht direkt der eigenen Ehrlichkeits-Regel 'Kaufgrößen anfangs deckeln (dünne Pools)' (§2) — ausgerechnet die größte Einzeltransaktion des Projekts verletzt sie, und 'alle bekommen mETF zum selben Kurs' verschleiert, dass dieser Kurs bereits den kollektiven Slippage-Verlust enthält. Ein Journalist rechnet das am Tag 1 nach ('Genesis-Teilnehmer verloren X % vor dem ersten Tick'). Fix: 'exakt' streichen, Genesis-Slippage vorab quantifizieren und ausweisen (die 'EINE Zahl'-Regel auf das Genesis-Fenster anwenden), Zap ggf. gestückelt über Zeit ausführen.
**lens:** promises

--- Eintrag 26 ---
**title:** Website-Plan enthält keinerlei nutzerseitige Risiko-Offenlegung (Smart-Contract, Bridge, Sequencer, Wrapper)
**section:** §9 Website / §7 Disclaimer
**severity:** major
**description:** Der Above-the-fold-Plan (§9) besteht ausschließlich aus Kauf-Elementen (Live-Split, Backing-Batterie, 'Mit Karte kaufen') plus einer unspezifizierten 'Ehrlichkeitszeile'. Die Disclaimer-Liste in §7 deckt nur den Nicht-Fonds-Status ab ('kein ETF, keine Kollektivanlage...'), nicht die Anlagerisiken. Der Plan kennt intern alle relevanten technischen Risiken — Bunni-Exploit-Klasse (§4), Sequencer-Downtime (§5), Bridge-Abhängigkeit inkl. $50-Bridge-Test (§6/§11), Verwahrer-Risiko gewrappter Assets (§6) — aber keines davon ist als Nutzer-Disclosure auf der Website vorgesehen. Kombiniert mit 'WIR können dein Geld nicht verlieren' und der Karten-Kauf-Zielgruppe ('Normies', §9) ist das genau das Muster 'Risiken intern bekannt, Käufern verschwiegen', das Regulatoren und Presse zitieren. Fix: Risiko-Sektion (Smart-Contract-, Bridge-, L2/Sequencer-, Depeg-Risiko) als Pflicht-Element in den Website-MVP (§11 Schritt 5) aufnehmen.
**lens:** promises

--- Eintrag 27 ---
**title:** 'Eine Zahl, nicht zwei — einen dritten Fall gibt es nicht' wird vom eigenen Buyback-Mechanismus widerlegt
**section:** §2 Garderoben-Marke / §4 FeeHook
**severity:** minor
**description:** §2 behauptet apodiktisch, Token-Preis und Tresor-Inhalt seien 'eine Zahl, nicht zwei' und einen dritten Fall gebe es nicht. §4 spezifiziert aber einen Fee-Schalter mit dem Zweig 'unter NAV → Buyback&Burn (schließt Discount)' — dieser Zweig existiert nur, weil Marktpreis und NAV eben zwei Zahlen sind, die abweichen können. Die Abweichung wird real, sobald die Arbitrage-Tür klemmt (Quarantäne-Freeze, Circuit Breaker, Sequencer-Pause, dünne Pools). Auch 'Tür 2 erzwingt, dass der Marktpreis NIE nennenswert abweicht' (§2) gilt nur bei funktionierendem Redeem. Fix: auf 'Arbitrage hält den Preis normalerweise nahe am Korbwert' abschwächen; Absolutbegriffe ('nie', 'gibt es nicht') aus allen käuferzugewandten Texten entfernen.
**lens:** promises

--- Eintrag 28 ---
**title:** Backtest als 'bester Werbe-Chart' und Dauer-Copy 'Deckung steigt' sind Performance-Werbung mit Zukunftsversprechen
**section:** §9 Website & Content
**severity:** minor
**description:** §9 plant, den Backtest bei positivem Ausgang als zentrales Werbemittel einzusetzen ('Gewinnt er → bester Werbe-Chart') — Werbung mit hypothetischer, rückgerechneter Performance ohne geplante Warnhinweise ist ein klassischer Aufsichts-Trigger (auch in CH via UWG/FIDLEG-Umfeld) und zudem Selektionsbias per Design: verliert der Backtest, wird er unterdrückt (Kill-Kriterium), gewinnt er, wird er Werbung. Die Backing-Batterie-Copy '100,37 % — steigt' baut zusätzlich ein dauerhaftes Zukunftsversprechen ins UI ein, das bei jedem Quarantäne-/Depeg-Ereignis nachweislich falsch wird. Fix: Backtest nur mit 'simulierte, keine echte Performance'-Kennzeichnung verwenden; '— steigt' durch neutralen Ist-Wert plus Verlaufs-Chart ersetzen.
**lens:** promises

--- Eintrag 29 ---
**title:** 72h-Genesis-Fenster: Verwahrung der Publikums-ETH ist ungeregelt
**section:** §3 Launch-Mechanik
**severity:** minor
**description:** Während des 72h-Genesis-Fensters zahlen Fremde ETH ein, das erst am Ende in den Korb konvertiert wird. Der Plan spezifiziert nicht, wo dieses ETH liegt (Escrow-Contract mit Refund-Pfad vs. Founder-Wallet), was bei Abbruch/Untererfüllung passiert, und dass die Teilnehmer 72h ungedecktes Gegenparteirisiko tragen — in genau dem Zeitfenster, in dem noch kein Audit-geschützter Vault involviert sein muss. Entgegennahme von Publikumsgeldern vor Produktstart ist zudem ein eigenes aufsichtsrechtliches Thema (Einlagen-Charakter), das die FINMA-Voranfrage (§7) explizit abdecken sollte, im Plan aber nicht erwähnt wird. Fix: Genesis als auditierter Escrow-Contract mit permissionless Refund spezifizieren und in die FINMA-Anfrage sowie in §10 (offene Entscheidungen, Genesis-Parameter) aufnehmen.
**lens:** promises

### verdicts

#### verdicts

--- Eintrag 1 ---
**title:** Hard price-floor claim ("nie unter Korbwert") is mathematically false — the arbitrage band equals round-trip slippage+fees, which blows out exactly in a panic
**verdict:** partially-right
**reasoning:** Core is correct: the plan's absolute claims ('nie unter Korbwert', 'kein Panik-Abschlag', 'nie nennenswert abweichen') are false — arbitrage only pins price within the round-trip cost band, which widens with sell flow, and the reflexivity point (arb cycles depress NAV itself) is valid. But the quantification overreaches: the 20–33% haircut is the cost of liquidating a FULL cap-sized position at once, not the standing no-arb band. Marginal arbitrageurs redeem small amounts at small round-trip cost, so a 'persistent 10–30% discount before any arb fires' is wrong; discounts of that size only occur transiently under large concurrent exit flow. The plan contains the defect, but not at the persistent magnitude described.

--- Eintrag 2 ---
**title:** Genesis one-bundled-zap self-inflates the entry NAV and contradicts the plan's own chunked/randomized execution doctrine
**verdict:** confirmed
**reasoning:** Both legs hold. (1) The plan never specifies a marking convention, and no single convention makes its statements jointly true: under pool-spot marks (which any Backing-Batterie/NAV-ticker must use), the bundled zap's own price impact inflates day-1 NAV above deposits, falsifying 'Start-Market-Cap = was das Genesis-Fenster einsammelt'; under liquidation marks it is below deposits; §3's 'NAV ab Sekunde 1 = eingezahlter Wert / Token-Anzahl' is only true at execution marks, which then diverge immediately from any displayed on-chain NAV. The xy=k arithmetic checks out. (2) The internal contradiction is real and quoted accurately: §5 Phase 1 mandates chunked, time-randomized executions precisely because pre-announced trades are an MEV tax, yet §3 specifies ONE bundled zap at a publicly known time after a 72h window — the largest and most front-runnable trade in the design, and the sniper hook protects only the mETF/ETH pool, not the underlying purchases.

--- Eintrag 3 ---
**title:** Exit-liquidity rule "Gewicht ≤ TWAL/4" is unit-inconsistent, does not deliver loss-free exit, and is never cross-checked against the genesis raise target
**verdict:** confirmed
**reasoning:** All three sub-claims survive. (1) The plan's text literally compares a portfolio weight to a liquidity depth ('mehr Gewicht ... als sein Pool an Tiefe hat (Gewicht ≤ TWAL/4)') — sloppy at best, and the corrected reading is an absolute-NAV cap, not a weight cap. (2) Even corrected, 'Kein eigener großer Topf nötig' is oversold: unwinding a cap-sized position via constant-product pools realizes a 20–33% haircut the plan never quantifies (here the full-position framing is legitimate, since the claim under attack is about exit capacity). (3) The plan targets a 50k–500k$ genesis but nowhere checks that week-old pools on Chain 4663 — where bridged DOGE/PEPE/SHIB pools may not exist — have the required ≥4× depth per constituent. That consistency check is genuinely absent.

--- Eintrag 4 ---
**title:** "Deckung: 100,37% — steigt" is an incoherent metric: backing of a NAV-defined redeemable token is 100% by definition
**verdict:** confirmed
**reasoning:** Correct on the merits. mETF has no par value — a token is a pro-rata vault claim, so 'Deckung' has no reference against which >100% is meaningful. The two candidate readings both break as the reviewer describes: vault/market-cap >100% advertises a discount; coins-per-token vs genesis is index-divisor accretion mislabeled as coverage. It also creates the symmetric hazard that the same metric could print <100%, contradicting §1's '100 % gedeckt' invariant. The plan (§2 motor 4 'Deckung wächst', §9 '100,37 % — steigt') contains exactly this confusion; the proposed fix (display accretion, not coverage) is right. (The near-identical consistency-lens finding on the Backing-Batterie is treated as the duplicate.)

--- Eintrag 5 ---
**title:** 100x thesis is arithmetically inconsistent with the Phase-0 basket: bridged majors don't track the Robinhood-chain meme market
**verdict:** confirmed
**reasoning:** The plan states unconditionally 'mETF macht 100x, wenn der Meme-Markt der Chain 100x macht' while fixing a Phase-0 basket in which 3 of 4 slots are bridged DOGE/PEPE/SHIB, whose prices are set on their home markets and carry ~no beta to Robinhood-chain-native meme growth. Only the CASHCAT sleeve carries the thesis; at roughly equal weights the basket delivers ~26x in the plan's own 110M→11B scenario. The Phase-1 point is also fair: ramp-in, hysteresis and turnover caps structurally underweight the new coins that would drive a 100x. Nothing in the plan reconciles this.

--- Eintrag 6 ---
**title:** Phase-0 basket of freshly bridged majors violates the plan's own liquidity rule and its own "Liquiditätsleichen" doctrine
**verdict:** confirmed
**reasoning:** Kept as the canonical finding for this cluster (the consistency-lens and promises-lens versions are duplicates). The contradiction is real: §6 documents that wrapped foreign-chain memes are liquidity-dead (BONK: ~$132k) and forbids 'doppelt gewrappte Liquiditätsleichen', yet §5 builds 3 of 4 Phase-0 slots from bridged majors on an 8-day-old chain where §8 itself counts only '5 plain Memecoins' and no bridged-major pools. With TWAL≈0 for those tokens, the plan's own Holdings≤TWAL/4 rule forces their weights toward zero, making the stated basket inadmissible unless the project seeds the pools itself — which reintroduces the 'eigener großer Topf' §2 claims is unnecessary. The added points from the duplicates (DOGE exists on Ethereum only as a custodial wrap, so on 4663 it is the literal forbidden double-wrap; thin local pools make NAV marks manipulable) fold into this finding and also hold. §10's 'Start-Korb final / $50-Bridge-Test' acknowledges openness but never the rule violation.

--- Eintrag 7 ---
**title:** "Vault mintet mETF im Wert von exakt 100 €" contradicts the plan's own cost-transparency rule
**verdict:** confirmed
**reasoning:** Mechanically accurate: after zap fees and price impact the vault receives coins worth less than 100€ at any consistent mark, so minting 'exakt 100 €' of mETF either short-changes the buyer relative to the claim or dilutes existing holders. This sits directly against §2's own rule to show slippage+fees as one number before purchase. The two statements cannot both be true; the proposed restatement (mint ≈ 100€ minus the disclosed cost) is the honest version. Genuine, if minor, internal inconsistency.

--- Eintrag 8 ---
**title:** Price motor (2) counts buyers' own slippage as a holder gain — transient, symmetric, and capped by the plan's own buy-size limits
**verdict:** partially-right
**reasoning:** The economics are sound: motor (2) is mark-to-market uplift funded by new buyers' price impact — a transfer that reverses symmetrically on exit, and one the plan's own buy-size caps deliberately suppress. Listing it alongside market beta, rotation alpha and fee accretion inflates the motor count. However, the plan itself explicitly discloses the mirror image ('Verkaufsdruck: spiegelbildlich ... drückt die Memes selbst'), so this is a framing weakness rather than a concealed error, and the plan never labels the motors 'fundamentals'. Valid critique of promotional framing, overstated as an outright error.

--- Eintrag 9 ---
**title:** Market-size figures are internally inconsistent: CASHCAT peak ≈ entire current market, hollowing out the Rug-Diversifikation math
**verdict:** partially-right
**reasoning:** The title's 'internally inconsistent' overreaches: '$110M CASHCAT Peak' (§4) and '~110 Mio. $ Gesamt-Meme-Markt heute' (§2) are peak vs. current figures and can coexist if CASHCAT retraced. But the substantive point stands: with only 5 native memecoins (§8) and CASHCAT plausibly dominating the current market, the native sleeve is far more concentrated than the '5-coin Rug-Diversifikation' framing implies, a single CASHCAT rug takes out much more than ~20% of the native exposure, and the plan nowhere states current per-coin mcap or pool depth for the Phase-0 candidates. Real gap, mislabeled as a contradiction.

--- Eintrag 10 ---
**title:** Marketing sells an 'automatically managed basket of the hottest memecoins' — Phase 0 ships a static basket with no rotation
**verdict:** confirmed
**reasoning:** All quotes are accurate and the contradiction is unresolved in the plan: §1 sells 'automatisch verwalteter Korb der heißesten Memecoins', §2 lists rotation as price motor (3), §9 builds the 'Sunday Cut' content machine on weekly rotation — while §5 fixes the launch product as 'FESTER Korb ... Keine Rotation' and Phase 1 needs ~12+ candidates against §8's admitted 5. So at launch, an advertised price motor and the headline content format do not exist, for an indefinite period, and the basket is old bridged majors rather than 'die heißesten'. This directly violates the plan's own Ehrlichkeits-Regeln. Distinct from the legal 'Verwaltung' findings (different defect: marketing truthfulness, not regulatory classification).

--- Eintrag 11 ---
**title:** 'Nie unter Korbwert / jederzeit einlösbar / Eine Zahl, nicht zwei' is broken by the plan's own quarantine-freeze and dead-coin redeem mechanics
**verdict:** confirmed
**reasoning:** The plan simultaneously asserts 'Einen dritten Fall gibt es nicht' / 'nie unter Korbwert' (§2) and specs the third case in §4/§5: quarantine freeze, pro-coin try/catch on redeem, and discretionary wind-down. When a constituent rugs or turns honeypot, redeemers get either an unsellable token or a skipped position while burning full shares — the plan indeed never defines how quarantined/dead coins are marked in NAV or how partial redemption is compensated — and the market rationally prices a discount exactly when the floor claim is being tested. The Ehrlichkeits-Regeln cover market risk but not broken-constituent risk. Distinct from the slippage-band finding (different failure mechanism against the same claim), so both are kept.

--- Eintrag 12 ---
**title:** Legal thesis 'KEINE Verwaltung, statischer Wrapper, 1:1' is contradicted by Phase 0's own fee-reinvestment, buyback&burn, quarantine and wind-down powers
**verdict:** confirmed
**reasoning:** Kept as canonical for the 'Verwaltung' cluster (the promises-lens version is the duplicate). The inconsistency is textual and real: §7 rests the CISA/KAG defense on Phase 0 being a static 1:1 wrapper, yet Phase 0 as specced includes NAV-conditional fee deployment (Buyback&Burn under NAV — price stabilization — and basket purchases over NAV for holders' account), the fund-law term 'thesaurierend' in the plan's own copy, and discretionary quarantine/wind-down powers. The plan notices that rotation strengthens the Verwaltungs-These but never applies the same logic to its own Phase-0 fee machinery. The observation that accumulation-vs-distribution is a share-class distinction, not a fund/non-fund safe harbor, is also fair. The duplicate's strongest detail — §1 literally advertising 'automatisch verwalteter Korb' — reinforces this finding.

--- Eintrag 13 ---
**title:** 'Oracle-frei' story vs a v1 FeeHook whose fee switch requires on-chain NAV — and §4 contradicts its own v1/v2 boundary
**verdict:** confirmed
**reasoning:** The v1 FeeHook's Fee-Schalter branches on 'unter/über NAV', which necessarily requires an on-chain NAV computation over every constituent — including freshly bridged coins in thin, manipulable pools — while §4 itself defers 'NAV-abhängige' hook features to post-audit v2, citing the Bunni exploit class as the reason to wait. That is a genuine v1/v2 boundary contradiction, and the plan specifies no NAV source, TWAP, or staleness rules for the switch. Minor caveats: the 'Oracle-frei' claim in §5 is scoped to In-Kind-Redeem rather than the whole system, and the §9 Backing-Batterie can be computed off-chain (weaker sub-point). The core defect — an unspecified, manipulable NAV dependency in v1 that the plan's own risk taxonomy classifies as v2 — is squarely in the plan.

--- Eintrag 14 ---
**title:** Build-Prio #1 (Robinhood Connect card flow) serves only users the legal section requires you to geo-fence; German marketing copy violates the plan's own no-German-marketing rule
**verdict:** confirmed
**reasoning:** Kept as canonical (the promises-lens version is the duplicate). The headline contradiction is airtight from the plan's own text: §4 calls Robinhood Connect 'effektiv US', §7 mandates US geo-fencing, §9 makes embedding it Build-Prio #1 — the top funnel item addresses users who must be blocked, and §9 concedes CH users can't use it either. The 25M-Kunden growth thesis (§2) similarly collides with §4's own warning that the chain is not connected to the broker app. The German-copy point is the weakest leg — §7's rule targets EU marketing and the plan pairs German content risk with EU geoblocking — but by the plan's own cited BaFin doctrine ('deutsche Inhalte als Targeting') an all-German flagship headline is at minimum an unreconciled tension. Core finding stands.

--- Eintrag 15 ---
**title:** Phase-0 basket of bridged DOGE/PEPE/SHIB violates the plan's own 'Niemals doppelt gewrappte Liquiditätsleichen' rule and collapses the exit-liquidity story
**verdict:** refuted
**reasoning:** Duplicate. This is the same finding as the math-lens 'Phase-0 basket of freshly bridged majors violates the plan's own liquidity rule and its own Liquiditätsleichen doctrine' (confirmed and kept): same §5-vs-§6 rule violation, same TWAL→0 / weight→0 argument, same seeding-contradiction fix. Its incremental details (DOGE as wrap-of-a-wrap, CASHCAT-is-the-market concentration) are valid but are absorbed into the kept finding and the market-size finding respectively. Refuted as redundant, not as wrong.

--- Eintrag 16 ---
**title:** The 'decisive' kill-criterion backtest tests a rotation strategy that Phase 0 doesn't ship — and can't be run on 8 days of chain history anyway
**verdict:** confirmed
**reasoning:** All three legs check against the plan's text: §9's go/no-go backtest evaluates a rotating basket while §5's launch product has 'Keine Rotation', so the shipping product (static, CASHCAT-heavy) is never tested against 'Warum nicht einfach ETH?'; the required data does not exist on the real universe (mainnet live 8 days, 5 memecoins, 3-week lookback signal), and the plan never says which market's data would proxy or why it transfers; and §11 sequences the kill criterion as step 4, after the contracts and fork tests, sinking most build cost before the test that can kill the project. No part of the plan reconciles any of this.

--- Eintrag 17 ---
**title:** Genesis executes ONE bundled 50k–500k$ zap into pools the plan itself calls too thin for uncapped buys
**verdict:** confirmed
**reasoning:** Direct textual contradiction: §2 mandates 'Kaufgrößen anfangs deckeln (dünne Pools)' and 'Alle Kosten als EINE Zahl vor dem Kauf zeigen', yet §3 specifies the project's largest single trade as one bundled six-figure zap into those same thin pools, with contributors committing ETH 72h before the slippage is knowable. 'Alle zum selben Kurs' is technically true but that Kurs embeds the collective slippage loss, which §3's 'kein Kapital nötig' framing ignores. Distinct from the genesis NAV-inflation/MEV finding (different defects: participant cost & honesty-rule violation vs. marking inconsistency & front-running), so both are kept.

--- Eintrag 18 ---
**title:** 'Backing-Batterie: Deckung 100,37 % — steigt' is incoherent with 'Token-Preis = Tresor-Inhalt. Eine Zahl, nicht zwei' and the arbitrage peg
**verdict:** refuted
**reasoning:** Duplicate of the math-lens finding '"Deckung: 100,37%" is an incoherent metric' (confirmed and kept): same defect, same two-candidate-reference analysis, same proposed fix (display coins-per-token accretion instead of a coverage percentage). Adds no independent defect beyond the kept version. Refuted as redundant, not as wrong.

--- Eintrag 19 ---
**title:** Der eigene Pitch gesteht 'Verwaltung' — und zerstört damit die zentrale Rechtsverteidigung
**verdict:** refuted
**reasoning:** Duplicate of the consistency-lens finding 'Legal thesis KEINE Verwaltung ... contradicted by fee-reinvestment, buyback&burn, quarantine and wind-down powers' (confirmed and kept): same core defect (Phase 0 is not the static wrapper §7's defense requires; 'thesaurierend'; FeeHook as price stabilization; discretionary wind-down). Its incremental details — §1's literal 'automatisch verwalteter Korb' wording, the v2-management-fee implication, Sunday Cut as staged active management — are valid ammunition and are noted under the kept finding, but they argue the same defect. Refuted as redundant, not as wrong.

--- Eintrag 20 ---
**title:** '100 % gedeckt, jederzeit einlösbar' kollidiert mit Quarantäne-Freeze, try/catch-Teilredeem, Circuit Breaker und Sequencer-Pause
**verdict:** partially-right
**reasoning:** Substantially overlaps the kept consistency finding on quarantine/try-catch breaking the floor and 'dritten Fall' claims — the partial-redeem-semantics gap (what happens to the skipped coin's value share) is the same defect. Its genuinely novel and valid addition: '"100 % gedeckt" = WIR können dein Geld nicht verlieren' (§2) is a false absolute given the plan's own Bunni citation ($8.4M lost despite two audits) — a vault exploit loses exactly the holders' money, so the honest claim is 'non-custodial / kein Zugriff durch uns', not 'können nicht verlieren'. The circuit-breaker/sequencer-pause points are fair but derivative. Partially right: one distinct confirmed defect plus duplicated material.

--- Eintrag 21 ---
**title:** Phase-0-Korb (gebridgter DOGE) verstößt gegen das eigene 'Niemals doppelt gewrappt'-Verbot und die Liquiditätsregel
**verdict:** refuted
**reasoning:** Duplicate — third statement of the Phase-0-basket-vs-§6-doctrine finding (the math-lens version is confirmed and kept). Its specific contribution (DOGE exists on Ethereum only as a custodial wrap, so on 4663 it is the literal double-wrap with custodian counterparty risk, undermining '100 % gedeckt') is correct on the merits and is noted under the kept finding. Refuted as redundant, not as wrong.

--- Eintrag 22 ---
**title:** Build-Prio #1 (Robinhood Connect) targetiert die Jurisdiktion, die laut Rechtsteil geo-gefenced werden MUSS
**verdict:** refuted
**reasoning:** Duplicate of the consistency-lens finding on Build-Prio #1 vs. geo-fencing and German copy (confirmed and kept): same §4/§7/§9 collision, same German-website tension, same fix direction. Adds no independent defect. Refuted as redundant, not as wrong.

--- Eintrag 23 ---
**title:** 'Mintet exakt 100 €' und 'NAV ab Sekunde 1' ignorieren Slippage — Widerspruch zur eigenen Kosten-Transparenz-Regel
**verdict:** refuted
**reasoning:** Duplicate — this is the union of two kept findings: the '"exakt 100 €" contradicts the cost-transparency rule' finding (confirmed) and the 'ONE bundled genesis zap into thin pools violates Kaufgrößen-deckeln / EINE-Zahl rules' finding (confirmed). Every element here (mint <100€, genesis slippage, 'zum selben Kurs' embedding the loss, TWAP fix) appears in those. Refuted as redundant, not as wrong.

--- Eintrag 24 ---
**title:** 'Eine Zahl, nicht zwei — einen dritten Fall gibt es nicht' wird vom eigenen Buyback-Mechanismus widerlegt
**verdict:** refuted
**reasoning:** Duplicate in substance: the defect it establishes — that market price and Korbwert are two numbers that can diverge, so the absolute 'eine Zahl / nie' claims are false — is already confirmed via the slippage-band finding and the quarantine/dead-coin finding, and the deviation-when-redeem-breaks list (quarantine, circuit breaker, sequencer pause) repeats the latter. Its one fresh observation (the FeeHook's 'unter NAV → Buyback' branch presupposes the deviation the plan denies) is a neat rhetorical proof of the same already-confirmed defect, also touched by the Oracle-frei/FeeHook finding, and adds no new required fix. Refuted as redundant, not as wrong.

--- Eintrag 25 ---
**title:** Backtest als 'bester Werbe-Chart' und Dauer-Copy 'Deckung steigt' sind Performance-Werbung mit Zukunftsversprechen
**verdict:** confirmed
**reasoning:** Real gap: §9 plans to deploy a hypothetical, backtested performance chart as the central advertising asset with no simulated-performance labeling anywhere in the plan — a notable omission given the plan's otherwise disclaimer-heavy legal posture — and the publish-if-it-wins / suppress-if-it-loses structure is textually built into §9. The '— steigt' UI copy hard-codes a standing forward-looking promise that becomes demonstrably false at the first quarantine/depeg event. The '— steigt' sub-point brushes the (kept) Deckung-metric finding, but the defect here is different: unlabeled performance advertising, not metric incoherence. Confirmed as a minor finding.

--- Eintrag 26 ---
**title:** 72h-Genesis-Fenster: Verwahrung der Publikums-ETH ist ungeregelt
**verdict:** confirmed
**reasoning:** Genuine gap: §3 has strangers depositing ETH for 72h but specifies no escrow contract, refund path, abort/under-subscription handling, or counterparty-risk disclosure; §4's v1 contract list contains no genesis/escrow contract at all (so it is outside the defined audit scope even though §11 sequences the audit before genesis — the finding's 'no audited vault involved' aside is thus imprecise but directionally supported); §10's open decision covers only 'Dauer, Caps'; and the §7 FINMA-Voranfrage scope never mentions the deposit-taking question raised by collecting public funds pre-product. All as described.
