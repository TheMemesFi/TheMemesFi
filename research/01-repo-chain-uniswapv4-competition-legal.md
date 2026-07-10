# Prism-Repo, Robinhood Chain, Uniswap v4, Konkurrenz, Recht (Basis)

> **HISTORISCHE ROHRECHERCHE (09.07.2026).** Enthält auch später verworfene Designs und ist keine aktuelle Produkt-, Rechts-, Korb- oder Launch-Anweisung. Verbindlich ist nur `MASTERPLAN.md`.

> Roh-Recherche aus der Session vom 09.07.2026 (Workflow `wa5oy86fj`). Destillat steht im MASTERPLAN.md.


### research

--- Eintrag 1 ---
**key:** repo
**summary:** The repo github.com/0xsolazy/prism contains exactly three Solidity files (verified via GitHub API tree): PrismHook.sol (628 lines), PrismMirror.sol (161 lines), PrismArt.sol (225 lines). All were fetched verbatim from raw.githubusercontent.com.

WHAT EACH CONTRACT DOES: PrismHook is the core: a single contract that is simultaneously (a) the PRISM ERC-20 token (Solady ERC20, fixed 5000e18 supply minted to itself in the constructor), (b) a Uniswap v4 hook, and (c) the owner of one ETH/PRISM v4 LP position. Hook callbacks: getHookPermissions() enables ONLY afterSwap, and _afterSwap is a pure no-op returning (IHooks.afterSwap.selector, 0) — no beforeSwap, no liquidity hooks, no logic in any callback; the hook flag exists only to bind the pool to this address. A one-time onlyOwner seed(sqrtPriceX96, tickLower, tickUpper, liquidity) initializes the pool (currency0 = native ETH, currency1 = the hook itself, 1% fee, tickSpacing 200) and mints a position via PositionManager multicall. DN404-style logic in _afterTokenTransfer keeps each holder's NFT count equal to floor(ERC20 balance / 1e18): buys mint NFTs, fractional sells burn them permanently (ids are monotonic, 5000 is a ceiling). Permissionless pokeFees() collects swap fees by decreasing 0 liquidity on its own position and distributes ETH+PRISM pro-rata to NFT holders via per-share accumulators (1e12 scale); claim/claimMany/withdrawPending pay out (failed ETH sends credit a pending balance). PrismMirror is a stateless DN404-style ERC-721 facade ('Prism-LP'/'PRISM-LP') deployed by the hook's constructor: all reads delegate to the hook; transferFrom/approve forward to hook-side handleNFT* functions that validate and move the NFT plus 1 PRISM silently (transient-storage tstore/tload flag); event emitters are onlyHook. PrismArt is a pure library rendering fully on-chain generative SVG art (blueprint-style prism refraction diagram) with traits (Hue, Refractive Index, Wavelength) from keccak256(tokenId, hookAddress), returned as base64 data-URI JSON.

ETF/BASKET QUESTION: No — this is NOT an ETF/index/basket mechanic. Nothing is redeemable for a basket of tokens. It is a fractionalized single Uniswap v4 LP position: 5000 NFTs, each a pro-rata claim on the swap fees (ETH+PRISM) of one ETH/PRISM pool. Marketing: 'the first token where holding is providing liquidity.' Not rebasing either — 'Mirror' refers to the DN404 ERC-721 mirror pattern.

RED FLAGS: Remarkably few in the code itself. Only owner function is the one-time seed() (owner does pick initial price/tick range). No mint beyond constructor, no upgradability/proxy, no blacklist/pause/taxes, no honeypot pattern (sells never blocked), no hardcoded addresses (PoolManager/POSM/Permit2 are constructor immutables). Crucially there is NO function to withdraw principal liquidity — pokeFees only decreases 0 liquidity and the position NFT has no transfer-out path, so the LP appears locked forever. Correct-looking access control (onlyMirror, onlyHook, nonReentrant, self-transfer blocked to prevent fee double-harvest, pokeFees refuses to run mid-swap while PoolManager is unlocked). Minor: uint128 truncation of fee accumulators (safe at 1e12 scale per author comment but unenforced), uint32 tokenIds, gas-heavy large transfers (one loop iteration per whole token), NFT-only mirror transfers don't poke fees first (small fee leakage to recipient). The REAL red flag is verifiability: single squashed commit ('v1', 2026-05-28), no tests, no deploy scripts, no deployed addresses in the repo — cannot confirm deployed bytecode matches these files from the repo alone.

LICENSE/COMPILATION: All files MIT (SPDX headers; no LICENSE file in repo), pragma ^0.8.26 (genuinely needed — uses tstore/tload transient storage). Imports Solady (ERC20, Ownable, ReentrancyGuard, LibString, Base64), @uniswap/v4-core, @uniswap/v4-periphery (IPositionManager, Actions), permit2, and a local ./base/BaseHook.sol that is MISSING from the repo (404). No foundry.toml/remappings/lib — it does NOT compile standalone; it is a source-drop for reading.

WHO IS 0XSOLAZY: An anonymous developer. GitHub 0xsolazy (user id 10464628, an account id dating to ~2015), no name/bio, Twitter @0xsolazy, 26 followers, 4 repos all created late May 2026 (prism 7 stars/1 fork; dstable; pad; spectrum — the latter two empty). Natspec links project site prism.0xsolazy.eth.limo and project X @prism_lp. Zeneca's newsletter (Letter 117) says Prism is by anon 0xsolazy 'aided heavily by another anon who goes by Colby,' launched on Ethereum late May 2026; PRISM (CoinGecko 'prism-2') was ~$240/$1.2M mcap in early June 2026 after a ~$6M ATH. Local verbatim copies saved at /private/tmp/claude-501/-Users-hazar/1d6ecbf0-72ca-4d1d-b6b9-3deee812f22f/scratchpad/prism/.

##### keyFacts
- The repo contains exactly 3 files (PrismArt.sol 10889 bytes, PrismHook.sol 27370 bytes, PrismMirror.sol 7547 bytes), default branch main, no LICENSE file, single commit 'v1' dated 2026-05-28, repo created 2026-05-26, 7 stars/1 fork — verified via GitHub API https://api.github.com/repos/0xsolazy/prism/git/trees/main?recursive=1
- PrismHook implements only the afterSwap hook callback and it is a pure no-op: getHookPermissions() sets only p.afterSwap = true, and _afterSwap returns (IHooks.afterSwap.selector, 0) with no logic — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismHook.sol
- PrismHook is itself the ERC-20 ('Prism'/'PRISM', fixed SUPPLY = 5000 ether minted to the contract in its constructor) and creates a native-ETH/PRISM v4 pool with 1% fee (POOL_FEE = 10_000), tickSpacing 200, hooks = itself — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismHook.sol
- The only onlyOwner function in the entire codebase is the one-time seed() which initializes the pool and mints the LP position; there is no function to withdraw principal liquidity (pokeFees calls DECREASE_LIQUIDITY with liquidity=0, the fee-collection idiom) — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismHook.sol
- The mechanic is DN404-style (explicitly credited: '@custom:inspired thanks to Vectorized's DN404'): _afterTokenTransfer realigns NFT count to floor(balance/1e18); each of max 5000 NFTs is a pro-rata claim on pool swap fees via accFeesPerShareETH/PRISM accumulators scaled 1e12 — NOT an ETF/basket token — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismHook.sol
- PrismMirror is a stateless ERC-721 facade ('Prism-LP'/'PRISM-LP') that delegates all state to the hook and forwards transfers to hook.handleNFTTransfer, which also silently moves 1 PRISM using a transient-storage (tstore/tload) silent flag — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismMirror.sol
- PrismArt is a pure library generating fully on-chain base64 SVG art (prism refraction blueprint) with traits Hue, Refractive Index, Wavelength derived from bytes of keccak256(tokenId, hookAddress) — https://raw.githubusercontent.com/0xsolazy/prism/main/PrismArt.sol
- All three files are MIT-licensed with pragma solidity ^0.8.26; imports are Solady, @uniswap/v4-core, @uniswap/v4-periphery, permit2, and a local ./base/BaseHook.sol which is MISSING from the repo (raw URL returns 404), so the repo does not compile standalone — https://raw.githubusercontent.com/0xsolazy/prism/main/base/BaseHook.sol returns 404
- 0xsolazy is an anonymous GitHub user (id 10464628) with no name/bio/location, twitter_username 0xsolazy, 4 public repos (prism, dstable, pad, spectrum) all created May 26-31 2026 — https://api.github.com/users/0xsolazy
- The project site prism.0xsolazy.eth.limo markets it as 'the first token where holding is providing liquidity'; each whole PRISM auto-mints one NFT = 1/5000 share of the v4 LP position; fractional sells burn NFTs permanently — https://prism.0xsolazy.eth.limo/
- Zeneca's newsletter (Letter 117) reports Prism is by anon 0xsolazy aided by anon 'Colby', launched on Ethereum late May 2026, ~$240 price / ~$1.2M mcap after ~$6M ATH as of the article date — https://www.zeneca.xyz/p/letter-117-the-prism-ecosystem
- PRISM is listed on CoinGecko under the slug prism-2 — https://www.coingecko.com/en/coins/prism-2

##### sources
- https://github.com/0xsolazy/prism
- https://raw.githubusercontent.com/0xsolazy/prism/main/PrismHook.sol
- https://raw.githubusercontent.com/0xsolazy/prism/main/PrismMirror.sol
- https://raw.githubusercontent.com/0xsolazy/prism/main/PrismArt.sol
- https://api.github.com/repos/0xsolazy/prism/git/trees/main?recursive=1
- https://api.github.com/repos/0xsolazy/prism
- https://api.github.com/users/0xsolazy
- https://github.com/0xsolazy
- https://prism.0xsolazy.eth.limo/
- https://www.zeneca.xyz/p/letter-117-the-prism-ecosystem
- https://www.coingecko.com/en/coins/prism-2
**confidence:** high

--- Eintrag 2 ---
**key:** robinhood-chain
**summary:** Robinhood Chain is LIVE on public mainnet as of July 2026. Timeline: announced June 30, 2025 at Robinhood's Cannes/EthCC event (alongside tokenized stocks on Arbitrum One); public testnet launched February 10, 2026 (processed 200M+ transactions); public mainnet launched July 1, 2026. It is an Ethereum Layer 2 built with the Arbitrum stack (Orbit / "Arbitrum Platform"), settling to Ethereum, with ~100ms block times.

(1) STATUS: Mainnet live since July 1, 2026; the testnet (chain ID 46630, faucet at faucet.testnet.chain.robinhood.com) remains available for developers. This is confirmed by Robinhood's own newsroom, Arbitrum's official blog, The Block, and the ArbitrumDAO forum factsheet.

(2) PERMISSIONLESS: Yes. Robinhood's mainnet announcement explicitly calls it "a permissionless Layer 2 blockchain" and "a permissionless environment for builders to innovate seamlessly." The developer docs describe standard, unrestricted Foundry/Hardhat contract deployment ("fully EVM-compatible, so smart contracts written in Solidity or Vyper deploy without modification") with no allowlist mentioned. Confirmed in practice: third parties deployed memecoins (e.g. CASHCAT) within days of launch, and CEO Vlad Tenev said the "permissionless architecture does not discriminate."

(3) WHAT'S DEPLOYED: Chain ID 4663 (mainnet) / 46630 (testnet). Public RPC: https://rpc.mainnet.chain.robinhood.com (also Alchemy https://robinhood-mainnet.g.alchemy.com/v2/{KEY}, plus QuickNode, Blockdaemon, dRPC, Validation Cloud); sequencer feed wss://feed.mainnet.chain.robinhood.com. Public Blockscout explorers: robinhoodchain.blockscout.com (mainnet) and explorer.testnet.chain.robinhood.com (testnet). Live on it: Robinhood Stock Tokens (tokenized U.S. stocks/ETPs — standard ERC-20s issued by Robinhood Assets (Jersey) Limited as "tokenized debt securities," tradable 24/7 in 120+ countries but NOT offered in the US, Canada, UK, Switzerland, UAE); Uniswap (v2, v3, v4, UniswapX); Pleiades (proprietary AMM / prop trading venue); Lighter (perps DEX, with $11M LIT token incentives); Robinhood Earn onchain lending (~7% APY on USDG for U.S. users); Chainlink powering the cross-chain oracle layer; Alchemy and BitGo integrations; third-party venues named for stock-token trading include Rialto, 1inch, and Arcus. Third-party memecoins also exist (CASHCAT peaked near $110M market cap).

(4) UNISWAP: Yes — actually live, not just announced. Uniswap v2, v3, v4 AND UniswapX deployed on Robinhood Chain from day one (Uniswap blog, July 2, 2026: "Uniswap serves as the primary public AMM on Robinhood Chain"). The official Uniswap v4 deployments page lists Robinhood Chain (4663) with PoolManager 0x8366a39cc670b4001a1121b8f6a443a643e40951 plus PositionManager, Quoter, StateView, Universal Router, Permit2 — i.e., the full hooks-capable v4 stack is on the chain. Volume traction: $250M in under a week; $500M 24h volume by July 8, 2026 — the largest Uniswap deployment by volume outside Ethereum mainnet. Pleiades runs a separate proprietary AMM; no source confirms whether it uses v4 hooks.

(5) TOKEN STANDARDS / BRIDGING / GAS: Native gas token is ETH. Standard EVM token contracts; Stock Tokens are "standard ERC-20 tokens that can be held, transferred, and composed into applications onchain" — freely transferable in the secondary market, though primary issuance/redemption is restricted to KYB'd Authorised Participants (initially only BBVI). Bridging is via the canonical Arbitrum bridge to Ethereum "or one of several cross-chain routes," with Chainlink providing the cross-chain oracle layer. Promotional 90-day zero gas fees for Robinhood Wallet transactions at launch. Note: as an Arbitrum-Platform chain, 10% of net protocol fees flow back to the Arbitrum ecosystem (8% DAO treasury, 2% Developer Guild).

(6) MEMECOIN/THIRD-PARTY TOKEN POLICY: No formal restrictions found — the chain's open deployment model allows anyone to launch tokens. Tenev's public stance shifted within a week: on July 3, 2026 (CNBC) he dismissed memecoins, saying crypto's future is tokenized RWAs; after the CASHCAT memecoin surged 900–1,900% to ~$110M market cap on the new chain, he posted on X on July 8, 2026 that "Robinhood Chain works great for meme tokens" and that the permissionless architecture "does not discriminate."

CAVEAT ON SOURCES: some support/aggregator articles written before July 2026 (e.g. an eco.com support page) still describe the chain as "in development" with stock tokens on Arbitrum One — that is outdated; primary sources (Robinhood newsroom, Arbitrum blog, Uniswap blog, Robinhood docs, live Blockscout explorer) confirm mainnet is live.

##### keyFacts
- Robinhood Chain public mainnet launched July 1, 2026, built with the Arbitrum Platform (Orbit stack), settling to Ethereum, ~100ms block times — https://blog.arbitrum.io/robinhood-chain-mainnet/ and https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/ (July 1, 2026)
- Public testnet launched February 10, 2026 and processed 200M+ transactions before mainnet — https://robinhood.com/us/en/newsroom/robinhood-chain-launches-public-testnet/ and https://fortune.com/2026/02/10/robinhood-launches-test-version-of-its-own-blockchain/ (Feb 10, 2026)
- Original announcement: June 30, 2025 at Robinhood's Cannes event (EthCC week), alongside 200+ tokenized stocks/ETFs for EU users on Arbitrum One — https://www.globenewswire.com/news-release/2025/06/30/3107675/0/en/Robinhood-Launches-Stock-Tokens-Reveals-Layer-2-Blockchain-and-Expands-Crypto-Suite-in-EU-and-US-with-Perpetual-Futures-and-Staking.html and https://www.coindesk.com/business/2025/06/30/robinhood-pushes-deeper-into-crypto-with-own-blockchain-tokenized-stock-launch (June 30, 2025)
- Permissionless: Robinhood's mainnet press release calls it 'a permissionless Layer 2 blockchain' and 'a permissionless environment for builders to innovate seamlessly' — https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/ (July 1, 2026); docs show unrestricted Foundry/Hardhat deployment — https://docs.robinhood.com/chain/deploy-smart-contracts/
- Chain ID 4663 (mainnet) / 46630 (testnet); public RPC https://rpc.mainnet.chain.robinhood.com; Alchemy endpoint robinhood-mainnet.g.alchemy.com; sequencer feed wss://feed.mainnet.chain.robinhood.com; explorers robinhoodchain.blockscout.com and explorer.testnet.chain.robinhood.com; native gas token ETH — https://docs.robinhood.com/chain/connecting/ and https://chainlist.org/chain/4663
- Uniswap v2, v3, v4, and UniswapX went live on Robinhood Chain at launch (July 2, 2026), 'the primary public AMM on Robinhood Chain' — https://blog.uniswap.org/robinhood-chain-is-live (July 2, 2026)
- Uniswap v4 (hooks-capable) officially deployed on Robinhood Chain: PoolManager 0x8366a39cc670b4001a1121b8f6a443a643e40951, plus PositionManager, Quoter, StateView, Universal Router, Permit2 — https://developers.uniswap.org/docs/protocols/v4/deployments
- Uniswap on Robinhood Chain hit $250M volume in under a week and $500M 24h volume by July 8, 2026 — highest-volume Uniswap deployment outside Ethereum mainnet — https://cryptobriefing.com/uniswap-250m-volume-robinhood-chain/ and https://cryptobriefing.com/robinhood-chain-500m-uniswap-volume/ (July 2026)
- Also live at launch: Pleiades proprietary AMM (prop trading venue), Lighter perps DEX ($11M LIT incentives), Robinhood Earn lending (~7% APY on USDG for US users), Chainlink cross-chain oracle layer, Alchemy and BitGo integrations — https://www.theblock.co/post/406918/... (July 1, 2026) and https://genfinity.io/2026/07/01/robinhood-chain-mainnet-launch-chainlink-oracle-integration/
- Stock Tokens are standard ERC-20 tokens, freely transferable and composable onchain, issued by Robinhood Assets (Jersey) Limited as tokenized debt securities (economic exposure, no legal/beneficial rights in underlying stock); primary issuance restricted to KYB'd Authorised Participants (initially only BBVI); not offered in US, Canada, UK, Switzerland, UAE; available in 120+ countries — https://docs.robinhood.com/chain/stock-tokens/ and https://www.theblock.co/post/406918/... (July 1, 2026)
- Bridging: canonical Arbitrum bridge to Ethereum plus 'several cross-chain routes'; Chainlink powers the cross-chain oracle layer — https://docs.robinhood.com/chain/connecting/ and https://genfinity.io/2026/07/01/robinhood-chain-mainnet-launch-chainlink-oracle-integration/ (July 1, 2026)
- Memecoins: CASHCAT memecoin deployed by third parties days after launch, surged 900-1,900% to ~$110M peak market cap; Tenev dismissed memecoins on CNBC July 3 but on July 8 posted that 'Robinhood Chain works great for meme tokens' and the permissionless architecture 'does not discriminate'; no formal restrictions on third-party tokens found — https://cryptobriefing.com/robinhood-ceo-embraces-memecoins-cashcat-chain/ (July 8, 2026)
- Arbitrum ecosystem fee share: 10% of net protocol fees from Robinhood Chain flow to Arbitrum (8% DAO treasury, 2% Developer Guild) — https://forum.arbitrum.foundation/t/arbitrumdao-factsheet-robinhood-chain-mainnet-launch/31041
- Launch promo: 90 days of no gas fees for Robinhood Wallet transactions and zero fees on Lighter perpetuals — https://www.theblock.co/post/406918/robinhood-chain-goes-live-mainnet-alongside-24-7-tokenized-stocks-lighter-perps-planned-crypto-agentic-trading (July 1, 2026)

##### sources
- https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/
- https://blog.arbitrum.io/robinhood-chain-mainnet/
- https://robinhood.com/us/en/newsroom/robinhood-chain-launches-public-testnet/
- https://blog.uniswap.org/robinhood-chain-is-live
- https://developers.uniswap.org/docs/protocols/v4/deployments
- https://docs.robinhood.com/chain/connecting/
- https://docs.robinhood.com/chain/deploy-smart-contracts/
- https://docs.robinhood.com/chain/stock-tokens/
- https://www.theblock.co/post/406918/robinhood-chain-goes-live-mainnet-alongside-24-7-tokenized-stocks-lighter-perps-planned-crypto-agentic-trading
- https://cryptobriefing.com/robinhood-ceo-embraces-memecoins-cashcat-chain/
- https://cryptobriefing.com/uniswap-250m-volume-robinhood-chain/
- https://cryptobriefing.com/robinhood-chain-500m-uniswap-volume/
- https://forum.arbitrum.foundation/t/arbitrumdao-factsheet-robinhood-chain-mainnet-launch/31041
- https://chainlist.org/chain/4663
- https://robinhoodchain.blockscout.com/
- https://explorer.testnet.chain.robinhood.com/
- https://genfinity.io/2026/07/01/robinhood-chain-mainnet-launch-chainlink-oracle-integration/
- https://fortune.com/2026/02/10/robinhood-launches-test-version-of-its-own-blockchain/
- https://www.globenewswire.com/news-release/2025/06/30/3107675/0/en/Robinhood-Launches-Stock-Tokens-Reveals-Layer-2-Blockchain-and-Expands-Crypto-Suite-in-EU-and-US-with-Perpetual-Futures-and-Staking.html
- https://www.coindesk.com/business/2025/06/30/robinhood-pushes-deeper-into-crypto-with-own-blockchain-tokenized-stock-launch
**confidence:** high

--- Eintrag 3 ---
**key:** v4-etf-design
**summary:** ## Building a "Meme ETF Coin" with Uniswap v4 Hooks — Research Findings

### 1. Uniswap v4 hooks fundamentals (status as of mid-2026)

v4 is live and mature. It launched Jan 31, 2025 on ~10-12 chains (Ethereum, Base, Arbitrum, OP Mainnet, Polygon, BNB, Blast, Avalanche, World Chain, Zora Network; Unichain shortly after), and by mid-2026 is on 15+ networks including Monad, Linea, and Tempo, having overtaken v3 as the default target for new DEX experiments (blog.uniswap.org, blockworks.com, support.uniswap.org). Over 3,200 hook contracts have been deployed.

Architecture: a singleton PoolManager with flash accounting via EIP-1153 transient storage — all balance changes are tracked as "deltas" inside a lock/unlock and net-settled once at the end. Multi-hop and multi-pool operations are dramatically cheaper than v3 (2 transfers instead of 4 per multihop; ~99% cheaper pool creation). This matters directly for a basket product: one unlock can touch N pools and settle net.

Hook surface: 10 callbacks — before/afterInitialize, before/afterAddLiquidity, before/afterRemoveLiquidity, before/afterSwap, before/afterDonate — plus 4 return-delta permissions (beforeSwapReturnDelta, afterSwapReturnDelta, afterAddLiquidityReturnDelta, afterRemoveLiquidityReturnDelta), 14 permission flags total, encoded in the least-significant bits of the hook contract's address (address is mined with CREATE2 / HookMiner).

What a hook CAN do:
- Take hook fees on swaps via poolManager.take() plus a returned BeforeSwapDelta/afterSwap delta (separate from LP/protocol fees).
- Implement custom curves: with BEFORE_SWAP_FLAG + BEFORE_SWAP_RETURNS_DELTA_FLAG, the hook can fully "eject" the native concentrated-liquidity math and price the trade itself.
- NoOp / async swaps: consume the entire exact-input amount in beforeSwap (returning a delta that zeroes the core swap) and satisfy the user by custom logic — the basis for model (b) below. OpenZeppelin's uniswap-hooks library ships audited BaseCustomCurve and BaseAsyncSwap base contracts for exactly this.
- Dynamic fees: pool must be created with DYNAMIC_FEE_FLAG; fee set per-swap by returning fee | OVERRIDE_FEE_FLAG from beforeSwap, or via updateDynamicLPFee.

What a hook CANNOT do / limits: a pool's hook is fixed at initialization (you can't swap hooks on an existing pool); return deltas must fit int128; take() is bounded by PoolManager's token balance; a static-fee pool's fee can't be overridden; hooks add per-swap gas; and hook code is a trust/rug/exploit surface — the Bunni v4 hook was drained of ~$8.4M in Sept 2025 via a rounding flaw despite audits by Trail of Bits and Cyfrin (Datawallet).

### 2. Three architectures for the basket mechanic

(a) Vault/wrapper token + fee-capture hook. A basket vault holds the underlying memecoins and mints/burns the ETF ERC-20; the ETF token trades on an ordinary v4 ETF/ETH pool whose hook only does fee capture → buybacks/bid-wall (Flaunch-style). Note ERC-4626 proper is single-asset; a multi-asset basket is closer to Reserve's Folio or ERC-7621 than vanilla 4626. Tradeoffs: simplest and cheapest per-swap (single-hop buys); secondary price can drift from NAV, so you still need a mint/redeem path for arbitrage; hook risk is isolated to fee logic.

(b) Hook with custom accounting (hook-routed basket swaps). Using an async-swap/custom-curve hook on the ETF/ETH pool: on buy, beforeSwap consumes the user's ETH, swaps it across the N underlying v4 memecoin pools (all inside one flash-accounting unlock), deposits into the vault, and mints ETF tokens at realized cost; on sell, it liquidates pro-rata and returns ETH. Tradeoffs: price is always exactly NAV-at-execution and no external LP is needed (the vault IS the liquidity); pricing-by-execution eliminates the oracle problem; but every trade costs N swaps' gas (linear in basket size — fine on Base/Unichain, painful on mainnet), each leg has price impact and MEV exposure, deltas must respect int128, and the hook becomes a large audited-money-holding attack surface. No production protocol does this today — it's genuine whitespace but also the riskiest build.

(c) Mint/redeem arbitrage (real-ETF model). ETF token trades on a normal v4 pool; a separate issuance contract lets anyone (permissionless "APs") mint by depositing the basket pro-rata in-kind, or redeem for the underlying pro-rata. Arbitrageurs keep market price ≈ NAV. This is exactly how Reserve Index DTFs work ("anyone can mint or redeem directly at real-time asset value with no authorized participants required") and how Alongside's AMKT works. Tradeoffs: battle-tested, needs no price oracle at all (in-kind transfers price themselves), simple pool; but raw mint/redeem UX requires holding all N tokens — solved with a "zap" router; tracking tightness depends on arb activity and underlying liquidity.

Recommended: (c) as the backbone + (a)'s fee-capture/buyback hook + a zap router that makes buying feel like buying a normal coin. Keep (b) as a v2 experiment.

### 3. Prior art

Index/basket protocols: Index Coop (Set Protocol / Index Protocol fork; flagship DPI now sunset/legacy, org still active — indexcoop.com); Alongside AMKT (onchain market index with vault + mint/redeem, live on Ethereum); Reserve Index DTFs / Folio (permissionless index tokens, NAV-based mint/redeem, governance + Dutch-auction rebalancing; powered CoinMarketCap's CMC20 index token launched Nov 2025 on BNB Chain); Alvara Protocol shipped ERC-7621 "Basket Token" standard to mainnet Oct 2025 (managed multi-token baskets with target weights and rebalancing as a standard interface). Meme-specific: GMCI Meme, Truflation MCI, and MarketVector MEMECOIN are mostly benchmarks; "Meme Index" (MEMEX) raised ~$4M in a 2025 presale offering four meme baskets, but is a governance/staking token rather than a hard-backed onchain ETF. Sommelier (vault strategy protocol) existed but its co-chain vault model is orthogonal to v4 hooks.

v4-hook launch platforms (all live, mostly on Base): Flaunch (fixed-price fair launch; 100% of fees to creators/community; Progressive Bid Wall hook converts accumulated fees into a buy wall just below spot); Doppler by Whetstone Research (Dutch-auction dynamic bonding curve inside a v4 hook; multicurve initializer; migration to V2/V3/V4/NoOp; powers Zora and others; has a TypeScript SDK); Clanker (agent-driven launcher with fee-management + MEV-module hooks); Zora Coins (ZoraV4CoinHook: multi-position liquidity, dynamic fees including a 99%→base "sniper tax" over the first 10 seconds, and automatic multi-hop conversion of collected fees through backing currencies into the payout token — a working production example of hook-routed multi-hop token conversion, i.e., mini basket-routing).

Has anyone built a v4-hook index/ETF? No major production protocol found. Closest: hackathon-scale "Dortfolio — turn any portfolio into a token" (awesome-uniswap-hooks list) and Semantic Layer's "Silicon Valley Fund" agent-managed fund hook. Existing index protocols (Reserve, Alvara) don't use v4 hooks; existing v4-hook platforms (Flaunch/Doppler/Zora) launch single coins, not baskets. A hook-native meme ETF is an open niche.

### 4. Hard problems

- Rebalancing: who sets weights (governance vs. rule-based market-cap) and how trades execute without being front-run. Best-known onchain answer is Reserve Folio's Dutch auctions with governance-bounded price brackets and per-token auction size caps. Memecoins add delisting/rug handling (need an emergency-eject path).
- NAV/pricing: illiquid memecoins have no Chainlink feeds; pool TWAPs are manipulable. v4's truncated geomean oracle hook caps per-block recorded price moves, raising manipulation cost, but doesn't eliminate risk. The strongest mitigation is designing so no oracle is needed: in-kind mint/redeem (model c) and pricing-by-execution (model b) are both oracle-free.
- MEV/sandwich: hook-routed basket trades are predictable multi-leg flows; each leg is sandwichable. Mitigations: per-leg slippage bounds, private orderflow, batch/uniform-clearing designs (Sorella's Angstrom, live in 2025, batches trades at one clearing price per block via hooks), dynamic-fee sniper taxes (Zora), and fee-funded bid walls (Flaunch).
- Gas: flash accounting means one unlock and netted settlement, but a basket buy is still ~linear in N swaps. Cap the basket (5-10 coins), deploy on an L2 (Base/Unichain), and/or amortize: hook accrues ETH per trade and executes basket purchases in periodic batches rather than per-swap.
- Liquidity bootstrapping: for the ETF token itself, reuse Doppler-style auctions or Flaunch fair launch; redemption quality is bounded by the underlying memecoin pools' depth — enforce minimum-liquidity criteria for basket inclusion (as GMCI does for its benchmark).
- Non-technical: a basket token marketed as an "ETF" invites securities scrutiny; naming and jurisdiction deserve counsel review.

### 5. Recommended MVP

Chain: Base (cheap gas, deepest v4 memecoin ecosystem, all major launchpads there). Model: hybrid (c)+(a), 4 contracts:
1. MemeETFToken.sol — plain OpenZeppelin ERC-20, mint/burn restricted to the vault.
2. BasketVault.sol — holds N underlying memecoins with fixed target weights (no rebalancing in v0); permissionless in-kind mint (deposit pro-rata basket → mint shares) and redeem (burn shares → receive pro-rata basket). Pattern-match Reserve's reserve-index-dtf Folio for the share math; add a governance-gated Dutch-auction rebalance module in v1.
3. ZapRouter.sol — periphery contract using v4-periphery/Universal Router: ETH in → N swaps (one flash-accounting unlock) → vault mint, and the reverse for exit. This delivers "buy it like a normal coin" UX without putting routing inside a hook.
4. ETFFeeHook.sol — hook on the canonical ETF/ETH v4 pool: dynamic-fee pool with a Zora-style launch sniper tax, afterSwap fee capture, and fees routed to Flaunch-style buyback/bid-wall support of the ETF price.

Reuse: uniswapfoundation/v4-template (Foundry scaffolding, Counter.sol example, HookMiner for flag-encoded addresses, deploy scripts); v4-periphery BaseHook; OpenZeppelin uniswap-hooks library (audited BaseHook, fee hooks, BaseCustomCurve, BaseAsyncSwap — the async base is the on-ramp for the v2 hook-routed-basket experiment); OpenZeppelin ERC-20; reserve-protocol/reserve-index-dtf as reference for mint/redeem and auction rebalancing; Doppler SDK for launch liquidity bootstrapping. Defer model (b) (every buy routes into the basket via a NoOp hook) until the vault+zap product proves demand — it's the most novel but highest-risk piece, and the Bunni exploit shows the cost of getting custom hook accounting wrong.

##### keyFacts
- Uniswap v4 went live January 31, 2025 on roughly a dozen chains including Ethereum, Base, Arbitrum, OP Mainnet, Polygon, BNB Chain, Blast, Avalanche, World Chain and Zora Network — https://blog.uniswap.org/uniswap-v4-is-here and https://blockworks.com/news/uniswap-v4-goes-live
- By mid-2026, Uniswap v4 is deployed on 15+ networks (adding Unichain, Monad, Linea, Tempo) and has overtaken v3 as the default deployment target for new DEX experiments — https://support.uniswap.org/hc/en-us/articles/7425482965517-Uniswap-v2-v3-and-v4
- v4 has 10 hook callbacks (before/after Initialize, AddLiquidity, RemoveLiquidity, Swap, Donate) plus 4 return-delta permissions, with the 14 permission flags encoded in the least-significant bits of the hook contract's address — https://docs.uniswap.org/contracts/v4/concepts/hooks and https://docs.uniswap.org/contracts/v4/reference/core/libraries/Hooks
- Custom accounting lets hooks take fees via poolManager.take() and return deltas that adjust both hook and router balances; custom curves that fully replace the concentrated-liquidity math require BEFORE_SWAP_FLAG + BEFORE_SWAP_RETURNS_DELTA_FLAG; deltas are bounded by int128 — https://developers.uniswap.org/contracts/v4/guides/custom-accounting
- Dynamic fees require the pool to be created with DYNAMIC_FEE_FLAG; hooks override the fee per-swap by returning fee | OVERRIDE_FEE_FLAG from beforeSwap or via updateDynamicLPFee — https://docs.uniswap.org/contracts/v4/concepts/dynamic-fees
- Flash accounting (EIP-1153 transient storage) nets all deltas in one lock and settles once, cutting multi-hop transfers from 4 to 2 and enabling cheap multi-pool basket routing in a single unlock — https://blog.uniswap.org/uniswap-v4 and https://threesigma.xyz/blog/defi/uniswap-v4-features-dynamic-fees-hooks-gas-saving
- OpenZeppelin maintains an audited uniswap-hooks library including BaseHook, BaseCustomCurve (replace swap math entirely) and BaseAsyncSwap (skip PoolManager execution of exact-input swaps for async/NoOp swap logic) — https://docs.openzeppelin.com/uniswap-hooks/base and https://github.com/OpenZeppelin/uniswap-hooks
- Reserve Index DTFs (Folio) offer permissionless NAV-based in-kind mint/redeem with no authorized participants, and rebalance to governance-set target weights via onchain Dutch auctions with price brackets and per-token auction size caps — https://docs.reserve.org/core-components/index-dtfs/overview and https://github.com/reserve-protocol/reserve-index-dtf
- CoinMarketCap and Reserve launched CMC20, a DeFi-native tradable top-20 crypto index token on BNB Chain, in November 2025 — https://www.prnewswire.com/news-releases/coinmarketcap-and-reserve-unveil-cmc20-the-first-defi-native-tradable-crypto-index-token-on-bnb-chain-302616571.html
- Alvara Protocol brought the ERC-7621 Basket Token standard (multi-token baskets with constituent membership, target weights, and rebalancing as standard interface elements) to public mainnet on October 14, 2025 — https://eips.ethereum.org/EIPS/eip-7621 and https://www.globenewswire.com/news-release/2025/10/14/3166319/0/en/Alvara-Protocol-Launches-on-Public-Mainnet-Bringing-ERC-7621-Basket-Token-Standard-to-Production.html
- Index Coop's flagship DeFi Pulse Index (DPI) is now marked as a sunset/legacy product, though the DAO and its Set Protocol fork (Index Protocol) remain active — https://www.indexcoop.com/products/defi-pulse-index
- Flaunch is a Base memecoin launchpad on v4 hooks: fixed-price 30-minute fair launch, 100% of trading fees to creators/community, and a Progressive Bid Wall hook that converts every 0.1 ETH of accrued fees into a buy wall just below spot — https://docs.flaunch.gg/community/whitepaper and https://www.blocmates.com/articles/flaunch-redefining-launchpads-with-fixed-price-fair-launch
- Doppler by Whetstone Research runs an entire Dutch-auction liquidity-bootstrapping process inside a v4 hook (dynamic bonding curves, multicurve initializer, migration to V2/V3/V4/NoOp) and exposes a TypeScript SDK — https://github.com/whetstoneresearch/doppler/blob/main/docs/Doppler.md and https://docs.doppler.lol/how-it-works/implementation
- Zora's ZoraV4CoinHook does multi-position liquidity, a dynamic-fee 'sniper tax' declining from 99% to base fee over the first 10 seconds, and automatic multi-hop conversion of collected fees through backing currencies into the payout token — https://docs.zora.co/coins/contracts/hook
- No major production v4-hook-based index/ETF token protocol exists as of mid-2026; the closest artifacts are hackathon-scale projects like Dortfolio ('turn any portfolio into a token') and Semantic Layer's agent-managed Silicon Valley Fund hook — https://github.com/fewwwww/awesome-uniswap-hooks and https://www.bitget.com/news/detail/12560604552639
- The 'Meme Index' (MEMEX) token raised ~$4M in presale with TGE April 2025, offering four meme baskets (Titan/Midcap/Moonshot/Frenzy), but functions as a governance/staking token rather than a hard-backed onchain basket — https://memeindex.com/ and https://icodrops.com/meme-index/
- GMCI Meme, Truflation MCI, and MarketVector MEMECOIN are memecoin indices used mainly as benchmarks; GMCI requires constituents to trade on major CEXs with custodian support — https://www.gmci.co/indices/gmci-meme and https://truflation.com/blog/truflation-launches-tradable-meme-coin-index
- v4's truncated geomean oracle hook caps how far the recorded price can move per block, making TWAP manipulation costlier but not impossible for illiquid tokens — https://blog.uniswap.org/uniswap-v4-truncated-oracle-hook and https://hacken.io/discover/uniswap-v4-truncated-oracle/
- Sorella Labs' Angstrom, live on v4 in 2025, batches trades at a uniform clearing price per block via hooks to neutralize sandwich attacks and auction ordering rights back to LPs — https://www.chaincatcher.com/en/article/2193421
- The Bunni v4 hook was exploited for ~$8.4M on September 2, 2025 via a rounding flaw in its liquidity distribution logic despite audits by Trail of Bits and Cyfrin — a cautionary tale for custom hook accounting — https://www.datawallet.com/crypto/uniswap-v4-explained
- uniswapfoundation/v4-template provides Foundry scaffolding with a Counter.sol example hook (beforeSwap/afterSwap), preconfigured PoolManager tests, deploy scripts, and HookMiner for mining flag-encoded hook addresses — https://github.com/uniswapfoundation/v4-template

##### sources
- https://blog.uniswap.org/uniswap-v4-is-here
- https://blockworks.com/news/uniswap-v4-goes-live
- https://support.uniswap.org/hc/en-us/articles/7425482965517-Uniswap-v2-v3-and-v4
- https://docs.uniswap.org/contracts/v4/concepts/hooks
- https://docs.uniswap.org/contracts/v4/reference/core/libraries/Hooks
- https://developers.uniswap.org/contracts/v4/guides/custom-accounting
- https://docs.uniswap.org/contracts/v4/concepts/dynamic-fees
- https://docs.uniswap.org/contracts/v4/quickstart/hooks/async-swap
- https://blog.uniswap.org/uniswap-v4
- https://app.uniswap.org/whitepaper-v4.pdf
- https://threesigma.xyz/blog/defi/uniswap-v4-features-dynamic-fees-hooks-gas-saving
- https://docs.openzeppelin.com/uniswap-hooks/base
- https://github.com/OpenZeppelin/uniswap-hooks
- https://github.com/uniswapfoundation/v4-template
- https://docs.reserve.org/core-components/index-dtfs/overview
- https://github.com/reserve-protocol/reserve-index-dtf
- https://docs.reserve.org/core-components/index-dtfs/rebalancing/technical-details
- https://www.prnewswire.com/news-releases/coinmarketcap-and-reserve-unveil-cmc20-the-first-defi-native-tradable-crypto-index-token-on-bnb-chain-302616571.html
- https://eips.ethereum.org/EIPS/eip-7621
- https://www.globenewswire.com/news-release/2025/10/14/3166319/0/en/Alvara-Protocol-Launches-on-Public-Mainnet-Bringing-ERC-7621-Basket-Token-Standard-to-Production.html
- https://www.indexcoop.com/products/defi-pulse-index
- https://docs.indexcoop.com/index-coop-community-handbook/protocols/index-protocol
- https://etherscan.io/token/0xf17a3fe536f8f7847f1385ec1bc967b2ca9cae8d
- https://docs.flaunch.gg/community/whitepaper
- https://www.blocmates.com/articles/flaunch-redefining-launchpads-with-fixed-price-fair-launch
- https://github.com/whetstoneresearch/doppler/blob/main/docs/Doppler.md
- https://docs.doppler.lol/how-it-works/implementation
- https://www.npmjs.com/package/@whetstone-research/doppler-sdk
- https://docs.zora.co/coins/contracts/hook
- https://docs.zora.co/coins
- https://github.com/fewwwww/awesome-uniswap-hooks
- https://www.quillaudits.com/research/uniswap-development/uniswap-v4/hooks-ecosystem
- https://www.bitget.com/news/detail/12560604552639
- https://memeindex.com/
- https://icodrops.com/meme-index/
- https://www.gmci.co/indices/gmci-meme
- https://truflation.com/blog/truflation-launches-tradable-meme-coin-index
- https://www.marketvector.com/indexes/digital-assets/marketvector-meme-coin
- https://blog.uniswap.org/uniswap-v4-truncated-oracle-hook
- https://hacken.io/discover/uniswap-v4-truncated-oracle/
- https://www.chaincatcher.com/en/article/2193421
- https://www.datawallet.com/crypto/uniswap-v4-explained
- https://hacken.io/discover/auditing-uniswap-v4-hooks/
- https://hookatlas.com/hooks
**confidence:** high

--- Eintrag 4 ---
**key:** competition
**summary:** YES — the "meme ETF coin" concept (one tradeable token representing a basket of memecoins) already exists as of July 2026, in multiple forms, though every on-chain implementation is tiny or effectively dead. The generic claim "first meme ETF coin" is NOT defensible.

WHAT EXISTS (by category):

1) On-chain single-token meme baskets (the exact concept):
- SoSoValue MEME.ssi (Base): the strongest precedent. A fully on-chain "spot index protocol" that wraps a multi-chain basket of large-cap memecoins (constituents ~$800M-$60B mcap) into one ERC-20 wrapped token, monthly rebalanced, tradeable on Uniswap v2/v3 on Base. Live since ~Dec 2024/Jan 2025 (ATH $1.13 on Jan 17, 2025). Currently ~$0.17, market cap ~$447K, ~$29K daily volume — live but micro-cap.
- Base MemeIndexer DTF "BDTF" (Base, Reserve protocol): a Decentralized Token Folio holding a curated basket of ~21 memecoins with liquidity on Base ($50K min liquidity to be included), launched early 2025 via Reserve's Index Protocol (permissionless on-chain index, mint/redeem against the basket). Considered a failure — 99Bitcoins reports the product "never found any success and never managed to attract a user base." A related memecoin ($DTF, dtf.fun) briefly hit ~$30M mcap in Nov 2024 but is separate from the folio itself.
- Meme Index / $MEMEX (Ethereum, memeindex.com): raised ~$4.4M in presale explicitly marketing itself as the "World's First Decentralized Meme Coin Index" with four risk-tiered baskets (Titan/Moonshot/MidCap/Frenzy). TGE April 2, 2025; fell 92% after Uniswap listing; now -98.9% from ATH with ~$39/day volume — effectively dead. This project's existence and marketing alone kills any generic "first" claim.
- Meme Perpetual Index $MEMEX (Solana, memexindex.com — different project, same ticker): an "autonomous index fund" token holding a basket of six Solana perp-culture/meme tokens, tradeable on Solana DEXes. Micro-cap, obscure.
- "TOTAL — The Meme Coins Index" (Solana/Raydium): a dead micro-attempt with ~$600 of liquidity on DexScreener — illustrating the space is littered with failed versions of this idea.
- Symmetry Finance (Solana): generic on-chain basket infrastructure — anyone can mint a basket token of up to 100 tokens (including meme/degen portfolios) with automated Dutch-auction rebalancing. Means permissionless memecoin basket tokens have been possible (and made) on Solana for years.
- Alongside AMKT (Ethereum/Base): live index token tracking top-25 crypto by market cap (includes majors, not meme-specific) — adjacent precedent for the "one token = index" mechanism.

2) Benchmark indices (not directly tradeable tokens):
- MarketVector MEMECOIN (VanEck subsidiary, launched May 2024): 6 largest memecoins (DOGE/SHIB/PEPE/WIF/FLOKI/BONK), 30% cap per coin. Benchmark only — no tradeable token found.
- GMCI Meme Index (GMMEME): ~25 memecoins, monthly rebalance. Tradeable as a PERPETUAL futures contract on Bitget since Dec 6, 2024 — a meme-basket perp, not a token.
- CoinDesk Memecoin Index (CDMEME): 50 most liquid memecoins, equal weight. Benchmark.
- Truflation Meme Coin Index (launched Oct 30, 2024, with Swiss firm Digital Asset Solutions): 8 memecoins across ETH/SOL/Base/DOGE; marketed as "the first tradable meme coin index," though the tradeable instrument was only "eventual"/via DAS's regulated platform and later via Limitless prediction markets — not a public basket token.

3) TradFi exchange-traded products (as of July 2026):
- NO pure memecoin-basket ETF has launched or been filed in the US. What exists is single-coin: REX-Osprey DOJE (first US memecoin ETF, Sept 18, 2025, 40-Act w/ Cayman sub), Grayscale GDOG (Nov 24, 2025), Bitwise BWOW, 21Shares TDOG (Jan 22, 2026, first directly SEC-approved spot DOGE ETF, ~$4.1M AUM May 2026; DOGE ETF suite combined ~$15M). Canary Capital filed single-coin S-1s for PEPE (Apr 2026) and MOG — pending.
- Closest basket-ish TradFi product: T. Rowe Price Active Crypto ETF (TKNZ, NYSE Arca, SEC-approved June 12, 2026, debuting ~late June 2026): actively managed, holds 5-15 digital assets from an eligible list that includes DOGE and SHIB — a broad crypto ETF that MAY hold memecoins, not a meme basket.
- Meme-stock (not coin) products: Roundhill MEME ETF (meme stocks, launched Dec 2021, closed Dec 2023); Tuttle Capital Meme Stock Income Blast ETF (MEMY, launched Jan 20, 2026) — 15-30 meme STOCKS with put-spread income overlay.
- Bloomberg's Eric Balchunas predicted a memecoin-focused ETF could arrive by 2026; none live yet.

IS "FIRST MEME ETF COIN" DEFENSIBLE?
- Generic claim: No. MEMEX already used exactly this framing in 2025, and SoSoValue MEME.ssi is a live, functioning tokenized meme index with real (if small) liquidity. Reserve's BDTF and Symmetry baskets predate mid-2026 too.
- Scoped claims that might survive: (a) "First memecoin index token on Robinhood Chain" — plausibly true and currently unfalsified, since Robinhood Chain mainnet only launched July 1, 2026 (8 days ago) with Uniswap as a day-one AMM partner; but the scope is so new it's a trivially winnable race and hard to verify. (b) "First memecoin index implemented natively via Uniswap v4 hooks" — no existing v4-hook meme index was found (v4 meme projects like Flaunch are launchpads/fee-routing hooks, not basket tokens), so this narrow mechanism-based claim is plausibly defensible pending deeper verification. (c) "First TradFi ETF holding a memecoin basket" would be defensible for an actual SEC-registered fund — none exists — but that requires being an ETF issuer, not a token. Any marketing should avoid the unscoped "first meme ETF coin" phrasing, which is factually contradicted by MEMEX and MEME.ssi.

##### keyFacts
- SoSoValue MEME.ssi is a live on-chain meme index token on Base: a wrapped ERC-20 backed by a basket of large-cap memecoins, monthly rebalanced, trading on Uniswap v3 (Base); price ~$0.17, market cap ~$447K, ~$29K 24h volume as of July 2026, ATH $1.13 on Jan 17, 2025 — https://sosovalue.com/assets/cryptoindex/ssimeme and https://www.coingecko.com/en/coins/meme-ssi
- Meme Index ($MEMEX, memeindex.com, Ethereum) marketed itself as the 'World's First Decentralized Meme Coin Index' with four risk-tiered memecoin baskets, raised ~$4.4M in presale, TGE April 2, 2025, fell 92% after Uniswap listing and now trades ~$39/day volume at -98.9% from ATH — https://memeindex.com/ , https://theholycoins.com/news/meme-index-memex-coin-drops-92-after-uniswap-listing-crypto-investors-in-the-presale-left-with , https://www.coingecko.com/en/coins/meme-index
- Base MemeIndexer DTF (BDTF) on Reserve protocol is an on-chain folio of ~21 memecoin communities with Base liquidity (min $50K liquidity per constituent), launched during the Nov 2024-early 2025 memecoin rally; 99Bitcoins reports the product failed to attract users — https://www.forbes.com/digital-assets/assets/base-memeindexer-dtf-bdtf/ , https://99bitcoins.com/news/presales/how-reserve-rights-rsr-secondary-crypto-project-dtf-failed/ , https://docs.dtf.fun
- GMCI Meme Index (GMMEME, ~25 memecoins) became tradeable as a perpetual futures contract on Bitget on Dec 6, 2024 — a meme-basket perp, not a token — https://www.globenewswire.com/news-release/2024/12/06/2992963/0/en/Bitget-Lists-GMCI-Meme-Index-Perpetual-Highlighting-Crypto-s-Meme-Culture.html
- MarketVector (VanEck) MEMECOIN index (6 largest memecoins: DOGE, SHIB, PEPE, WIF, FLOKI, BONK) launched May 2024 as a benchmark only, with no tradeable token — https://www.marketvector.com/indexes/digital-assets/marketvector-meme-coin , https://www.coindesk.com/markets/2024/05/09/vanecks-marketvector-starts-index-to-track-the-largest-meme-coins
- CoinDesk Memecoin Index (CDMEME) tracks 50 most-liquid memecoins equally weighted, benchmark only — https://indices.coindesk.com/coindeskmeme
- Truflation launched a 'first tradable' Meme Coin Index (8 coins: SHIB, PEPE, WIF, FLOKI, BONK, BRETT, POPCAT, DOGE) on Oct 30, 2024 with Swiss firm Digital Asset Solutions; tradeability was 'eventual'/via DAS's regulated platform and Limitless prediction markets, not a public basket token — https://truflation.com/blog/truflation-launches-tradable-meme-coin-index , https://truflation.com/blog/the-truflation-meme-coin-index-goes-live-on-limitless-prediction-markets
- Symmetry Finance on Solana provides permissionless on-chain basket tokens (up to 100 tokens per basket, including meme/degen portfolios) with automated rebalancing — generic infrastructure predating any 2026 'first' claim — https://symmetry.fi/
- No pure memecoin-basket ETF exists in US TradFi as of July 2026; live products are single-coin DOGE ETFs: REX-Osprey DOJE (first US memecoin ETF, Sept 18, 2025), Grayscale GDOG (Nov 24, 2025), Bitwise BWOW, and 21Shares TDOG (Jan 22, 2026, ~$4.1M AUM in May 2026) — https://www.ccn.com/education/crypto/dogecoin-etf-doje-launch-how-to-buy-risks/ , https://www.finder.com/stock-trading/dogecoin-etf , https://www.ccn.com/education/crypto/dogecoin-etf-watchlist-gdog-bwow-doje-txxd-how-to-invest/
- T. Rowe Price Active Crypto ETF (TKNZ) was SEC-approved June 12, 2026 for NYSE Arca: actively managed, holds 5-15 digital assets from a list including DOGE and SHIB — the closest TradFi product to a meme-containing basket, but broad-crypto rather than meme-only — https://www.blockhead.co/2026/06/16/sec-approves-t-rowe-price-active-crypto-etf/ , https://www.coindesk.com/markets/2026/03/16/t-rowe-price-a-usd1-8-trillion-asset-manager-is-ready-to-put-dogecoin-and-shiba-inu-in-its-new-crypto-etf
- Canary Capital filed single-coin S-1s for a PEPE spot ETF (April 2026, still under SEC review as of June 2026) and a MOG Coin ETF — filings, not baskets — https://finance.yahoo.com/news/canary-capital-launch-first-memecoin-014747125.html
- Meme-stock (not memecoin) basket ETFs exist: Roundhill MEME ETF (Dec 2021, closed Dec 2023) and Tuttle Capital Meme Stock Income Blast ETF (MEMY), launched Jan 20, 2026, holding 15-30 meme stocks — https://markets.financialcontent.com/stocks/article/newsfile-2026-1-20-tuttle-capital-management-launches-the-tuttle-capital-meme-stock-income-blast-etf-memy
- Robinhood Chain (Arbitrum-based L2) mainnet launched July 1, 2026 with Uniswap as a day-one AMM partner; no memecoin index token was found on it yet, so a 'first on Robinhood Chain' scoped claim is plausibly defensible but only days-deep — https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/ , https://www.forbes.com/sites/ninabambysheva/2026/07/01/robinhood-launches-its-own-blockchain-new-stock-tokens-and-defi-products/
- Uniswap v4 hook memecoin projects exist (e.g., Flaunch launchpad on Base, fee-routing/buyback hooks) but no meme index/basket token implemented as a v4 hook was found, leaving a narrow 'first meme index via Uniswap v4 hooks' claim plausibly open — https://phemex.com/news/article/uniswap-v4-hook-protocol-spurs-new-meme-coin-trend-80556
- A second, unrelated Solana project also uses the MEMEX ticker: 'Meme Perpetual Index' (memexindex.com), an autonomous index token holding six Solana meme/perp-culture tokens, tradeable on Solana DEXes at micro scale — https://memexindex.com/
- Alongside AMKT is a live single-token index of the top ~25 crypto assets by market cap (monthly rebalanced) — an adjacent, non-meme-specific precedent for the one-token-index mechanism — https://coinmarketcap.com/currencies/alongside-crypto-market-index/

##### sources
- https://sosovalue.com/assets/cryptoindex/ssimeme
- https://ssi.sosovalue.com/en/buy/MEME.ssi
- https://www.coingecko.com/en/coins/meme-ssi
- https://memeindex.com/
- https://www.coingecko.com/en/coins/meme-index
- https://theholycoins.com/news/meme-index-memex-coin-drops-92-after-uniswap-listing-crypto-investors-in-the-presale-left-with
- https://99bitcoins.com/news/presales/final-chance-to-buy-first-ever-meme-index-crypto-memex-token-raises-nearly-4m/
- https://www.forbes.com/digital-assets/assets/base-memeindexer-dtf-bdtf/
- https://99bitcoins.com/news/presales/how-reserve-rights-rsr-secondary-crypto-project-dtf-failed/
- https://docs.dtf.fun
- https://app.reserve.org/
- https://github.com/reserve-protocol/reserve-index-dtf
- https://www.gmci.co/indices/gmci-meme
- https://www.globenewswire.com/news-release/2024/12/06/2992963/0/en/Bitget-Lists-GMCI-Meme-Index-Perpetual-Highlighting-Crypto-s-Meme-Culture.html
- https://www.marketvector.com/indexes/digital-assets/marketvector-meme-coin
- https://www.coindesk.com/markets/2024/05/09/vanecks-marketvector-starts-index-to-track-the-largest-meme-coins
- https://indices.coindesk.com/coindeskmeme
- https://truflation.com/marketplace/meme-index
- https://truflation.com/blog/truflation-launches-tradable-meme-coin-index
- https://truflation.com/blog/the-truflation-meme-coin-index-goes-live-on-limitless-prediction-markets
- https://financefeeds.com/truflation-and-digital-asset-solutions-introduce-the-first-tradable-meme-coin-index-bringing-broader-market-access-to-popular-meme-coins/
- https://symmetry.fi/
- https://memexindex.com/
- https://dexscreener.com/solana/dnajbm4d4urmkd3m3il8zkfjald7mjcfgoboawbtvuk
- https://www.ccn.com/education/crypto/dogecoin-etf-doje-launch-how-to-buy-risks/
- https://www.ccn.com/education/crypto/dogecoin-etf-watchlist-gdog-bwow-doje-txxd-how-to-invest/
- https://www.finder.com/stock-trading/dogecoin-etf
- https://www.blockhead.co/2026/06/16/sec-approves-t-rowe-price-active-crypto-etf/
- https://www.coindesk.com/markets/2026/03/16/t-rowe-price-a-usd1-8-trillion-asset-manager-is-ready-to-put-dogecoin-and-shiba-inu-in-its-new-crypto-etf
- https://finance.yahoo.com/news/canary-capital-launch-first-memecoin-014747125.html
- https://coingape.com/bloomberg-analyst-predicts-memecoin-etf-to-launch-by-2026/
- https://markets.financialcontent.com/stocks/article/newsfile-2026-1-20-tuttle-capital-management-launches-the-tuttle-capital-meme-stock-income-blast-etf-memy
- https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/
- https://www.forbes.com/sites/ninabambysheva/2026/07/01/robinhood-launches-its-own-blockchain-new-stock-tokens-and-defi-products/
- https://phemex.com/news/article/uniswap-v4-hook-protocol-spurs-new-meme-coin-trend-80556
- https://coinmarketcap.com/currencies/alongside-crypto-market-index/
**confidence:** high

--- Eintrag 5 ---
**key:** legal
**summary:** REGULATORY SCAN: token marketed as a "meme ETF" (basket of memecoins) — landscape only, not legal advice.

1) WHY "ETF" IS LEGALLY LOADED
US: An ETF is by definition a registered investment company (Investment Company Act 1940 / Rule 6c-11). A token that pools buyers' value into a managed/rebalanced basket hits two tripwires at once: (a) Howey — profits expected from the sponsor's basket selection/rebalancing effort; calling it an "ETF" is essentially self-incriminating marketing because it frames the token as an investment product; (b) unregistered investment company. Direct precedent: SEC v. BarnBridge DAO (Dec 2023) — a DeFi pooled-crypto product charged under BOTH the Securities Act and the Investment Company Act, $1.7M settlement, product shut down. That case shows the SEC treats pooled crypto baskets as funds, not just securities.

EU/Germany (most relevant — German-speaking founder): two layers.
- Fund layer: a token giving holders profit participation in a basket run per a defined investment policy can be a "collective investment undertaking" → AIF under AIFMD; in Germany, Investmentvermögen under KAGB §1 — BaFin authorisation/registration required (KAGB §§20, 44), no retail de minimis, and operating without authorisation is a criminal offence. If it qualifies as a fund unit it is a financial instrument → MiCA does NOT apply at all (MiCA excludes financial instruments; ESMA's March 2025 guidelines confirm classification is technology-neutral — the token wrapper changes nothing).
- MiCA layer: if the design avoids fund status (fully passive, rules-based, 1:1 redeemable, no manager discretion — the argument Reserve-style products rely on), it is an "other crypto-asset" under MiCA → white paper notification and Art. 7/29-style marketing rules: communications must be fair, clear, not misleading. Here the name itself is the problem: under ESMA's Guidelines on ETFs and other UCITS issues (ESMA/2014/937), the labels "ETF" / "exchange-traded fund" / "UCITS ETF" are reserved — products that are not UCITS ETFs must not use them. BaFin additionally notes that even a genuine single-crypto ETF is impermissible for German retail (UCITS diversification principle), and BaFin runs an active "name-and-warn" enforcement program under KMAG (e.g., DAO1 warning). German-language marketing/webinars/social media = soliciting into Germany even from an offshore entity; reverse-solicitation is a narrow exemption.
Bottom line: marketing a token as an "ETF" to EU retail very likely creates BOTH a misleading-marketing problem under MiCA/ESMA naming rules AND evidence for AIF/KAGB fund classification.

2) HOW EXISTING INDEX-TOKEN PROJECTS HANDLE IT
- Index Coop (DeFi Pulse Index): calls products "index tokens," never "ETF" in product names (only comparative copy like "digital upgrade to the traditional ETF structure" — itself borderline); heavy not-advice disclaimers; ToS "Restricted Persons" clause banning US citizens/residents/green-card holders and any jurisdiction where purchase is unlawful.
- Reserve Protocol: coined a new category term entirely — "DTF" (Decentralized Token Folio) — and stresses design features that undercut fund classification: permissionless creation, 100% on-chain backing, 1:1 redemption by the holder at any time with no custodian/manager involvement.
- Common toolkit across the space: invented terminology ("index token," "basket," "folio," "DTF"), geo-blocking of US IPs and ToS exclusions (pattern seen at ApeCoin staking, Hyperliquid, Polymarket), VPN-circumvention prohibitions in ToS, and mechanics-focused rather than returns-focused marketing.

3) ROBINHOOD CHAIN SPECIFICS
Robinhood Chain (Arbitrum Orbit L2, mainnet live July 2026) is documented as permissionless: "Anyone can interact with the network, build applications, and deploy smart contracts." No published policy on third-party token issuance, listing, or compliance requirements was found in the chain docs. Robinhood keeps its own regulated activity ring-fenced: its Stock Tokens are issued only by its Jersey entity (Robinhood Assets Jersey Limited), and the docs explicitly disclaim endorsement of ecosystem projects. Reports also mention compliance monitoring embedded at the chain level, and SEC guidance (Jan 2026) singles out third-party tokenized products for stricter scrutiny. Net: deploying on Robinhood Chain confers zero regulatory cover, and implying Robinhood association in marketing would be its own problem. (Confidence on this section is lower — docs are thin and the chain is new.)

4) PRACTICAL TAKEAWAYS (naming/marketing dos and don'ts)
- DO NOT use "ETF" in the token name, ticker, domain, or marketing aimed at EU/US retail. In the EU the term is effectively reserved for UCITS ETFs; using it invites BaFin name-and-warn action and is near per-se misleading under MiCA marketing rules. Use "index token," "basket," "folio," or a coined term (DTF-style).
- Design against fund classification, not just around the word: fully rules-based methodology, transparent on-chain backing, holder-initiated 1:1 redemption, no discretionary manager, no pooled profit promise. This weakens both AIF/KAGB and Howey/ICA analyses (it does not eliminate them — BarnBridge shows pooling alone can suffice for the SEC).
- Geo-fence and ToS-exclude US persons; decide deliberately whether you are marketing into the EU at all — German-language content targeting German retail means BaFin/KMAG and MiCA white-paper obligations apply regardless of where the entity sits.
- Avoid even comparative copy ("like an ETF, but on-chain") in EU-facing materials; describe mechanics (redeemable basket) not investment outcomes; no performance projections.
- Don't lean on Robinhood's brand or regulated status: the chain is permissionless, Robinhood disclaims endorsement, and third-party tokens on it get extra, not less, scrutiny.

##### keyFacts
- SEC charged BarnBridge DAO (Dec 2023) for an unregistered offering AND for operating pooled crypto-asset products as unregistered investment companies under the Investment Company Act of 1940; $1.7M settlement, product discontinued — direct precedent that a crypto basket token can be treated as an unregistered fund. https://www.sec.gov/newsroom/press-releases/2023-258
- ESMA Guidelines on ETFs and other UCITS issues (ESMA/2014/937): a fund that is not a UCITS ETF must use neither the 'UCITS ETF' identifier nor 'ETF' nor 'exchange-traded fund' — the ETF label is reserved in the EU. https://www.esma.europa.eu/document/guidelines-etfs-and-other-ucits-issues-0
- ESMA guidelines (March 2025) on qualifying crypto-assets as financial instruments confirm technology-neutral classification: a token that is a fund unit stays under UCITS/AIFMD/MiFID II, and MiCA does not apply to financial instruments. https://www.esma.europa.eu/sites/default/files/2025-03/ESMA75453128700-1323_Guidelines_on_the_conditions_and_criteria_for_the_qualification_of_CAs_as_FIs.pdf
- Under German KAGB, a token issuer promising collective investment of raised capital per a defined investment strategy with holders participating in profits/losses can be an Investmentvermögen requiring BaFin authorisation/registration (KAGB §§20, 44). https://www.bafin.de/EN/Aufsicht/FinTech/Geschaeftsmodelle/DLT_Blockchain_Krypto/Kryptotoken/Kryptotoken_artikel_en.html and https://www.globallegalinsights.com/practice-areas/blockchain-cryptocurrency-laws-and-regulations/germany/
- BaFin position: even a genuine exchange-traded retail fund tracking a single crypto asset is impermissible in Germany/EU under the UCITS risk-diversification principle; BaFin runs an active name-and-warn enforcement program under KMAG (e.g., DAO1 warning for unauthorized crypto services marketed via German-language channels). https://www.globallegalinsights.com/practice-areas/blockchain-cryptocurrency-laws-and-regulations/germany/ and https://www.bekm.us/dao1-bafin-warns-against-unauthorized-crypto-services/
- Index Coop markets DPI as an 'index token' with ToS barring US citizens/residents/green-card holders and all Restricted Persons in jurisdictions where purchase is unlawful; positions the product as an ERC-20 token, not a fund. https://www.indexcoop.com/products/defi-pulse-index and https://medium.com/indexcoop/the-definitive-guide-to-the-defi-pulse-index-61faae02e0c7
- Reserve Protocol coined the term 'DTF' (Decentralized Token Folio) for on-chain asset-backed index tokens, emphasizing permissionless creation, 100% on-chain backing, and holder-initiated 1:1 redemption without a custodian — deliberate avoidance of ETF/fund terminology. https://app.reserve.org/ and https://blog.reserve.org/introducing-the-reserve-index-protocol-8d0059978457
- Robinhood Chain docs describe the chain as permissionless ('Anyone can interact with the network, build applications, and deploy smart contracts'), publish no third-party token issuance/listing policy, and explicitly disclaim endorsement of ecosystem projects; Robinhood's own Stock Tokens are issued via Robinhood Assets Jersey Limited. https://docs.robinhood.com/chain/ and https://www.datawallet.com/crypto/robinhood-chain-explained
- SEC guidance (January 2026) on tokenized securities distinguishes issuer-sponsored tokenized securities from third-party products, with third-party products facing stricter scrutiny. https://www.techtimes.com/articles/319564/20260702/robinhood-chain-goes-live-tokenized-stocks-key-ownership-caveat.htm
- Geo-blocking of US users citing the regulatory environment is standard practice among token projects (ApeCoin staking blocked North America; Hyperliquid excludes the US in its Terms; Polymarket prohibits VPN circumvention). https://cryptopotato.com/apecoin-geo-blocks-north-american-users-from-staking/ and https://www.datawallet.com/crypto/hyperliquid-supported-and-restricted-countries

##### sources
- https://www.sec.gov/newsroom/press-releases/2023-258
- https://www.klgates.com/SECs-Settlement-With-BarnBridge-DAO-Implications-for-the-Future-of-DeFi-1-25-2024
- https://www.esma.europa.eu/document/guidelines-etfs-and-other-ucits-issues-0
- https://www.esma.europa.eu/sites/default/files/2025-03/ESMA75453128700-1323_Guidelines_on_the_conditions_and_criteria_for_the_qualification_of_CAs_as_FIs.pdf
- https://www.bafin.de/EN/Aufsicht/FinTech/Geschaeftsmodelle/DLT_Blockchain_Krypto/Kryptotoken/Kryptotoken_artikel_en.html
- https://www.globallegalinsights.com/practice-areas/blockchain-cryptocurrency-laws-and-regulations/germany/
- https://www.dechert.com/content/dam/dechert%20files/knowledge/publication/German-Regulatory-Framework-for-Market-Participants-in-Crypto-Assets.pdf
- https://www.bekm.us/dao1-bafin-warns-against-unauthorized-crypto-services/
- https://www.indexcoop.com/products/defi-pulse-index
- https://medium.com/indexcoop/the-definitive-guide-to-the-defi-pulse-index-61faae02e0c7
- https://app.reserve.org/
- https://blog.reserve.org/introducing-the-reserve-index-protocol-8d0059978457
- https://docs.robinhood.com/chain/
- https://www.datawallet.com/crypto/robinhood-chain-explained
- https://www.techtimes.com/articles/319564/20260702/robinhood-chain-goes-live-tokenized-stocks-key-ownership-caveat.htm
- https://blog.arbitrum.io/robinhood-chain-mainnet/
- https://cryptopotato.com/apecoin-geo-blocks-north-american-users-from-staking/
- https://www.datawallet.com/crypto/hyperliquid-supported-and-restricted-countries
- https://eur-lex.europa.eu/EN/legal-content/summary/european-crypto-assets-regulation-mica.html
**confidence:** high

### verification

--- Eintrag 1 ---
**key:** chain-status
**summary:** ADVERSARIAL VERIFICATION RESULT: Essentially all claims CONFIRMED, several via independent on-chain probes rather than just press sources. I could not refute any material claim; only minor nuances/overstatements found.

CLAIM-BY-CLAIM:
1. Mainnet launch July 1, 2026, Arbitrum Platform, Ethereum settlement, ~100ms blocks — CONFIRMED. Arbitrum blog (July 1, 2026) and Robinhood newsroom PR (July 1, 2026) both live and match. Independently verified: I queried https://rpc.mainnet.chain.robinhood.com directly on July 9, 2026 — chain ID 0x1237 (4663), latest block ~5,018,726 with timestamp = July 9, 2026 (chain live TODAY). Measured block time over the most recent 5,000 blocks: 503 seconds = ~100.6ms/block; Blockscout API reports average_block_time 101ms. Docs confirm 'Arbitrum Layer-2 Chain built on Ethereum, using Ethereum blobs for data availability'. Sequencer feed DNS (feed.mainnet.chain.robinhood.com) resolves to customer-origin.offchainlabs.com — independent proof Offchain Labs runs the infra. Genesis (block 1) timestamp is April 30, 2026, i.e., chain was spun up pre-launch; public launch July 1 stands.
2. Testnet Feb 10, 2026 + 200M txs — CONFIRMED with one nuance. Robinhood PR dated Feb 10, 2026 announces the public testnet; Fortune (Feb 10, 2026) confirms but notes it was 'publicly visible but restricted to a limited number of partners and participants' at launch — so 'public testnet' was initially partner-gated for participation. The 200M+ testnet transactions figure is confirmed by the official ArbitrumDAO factsheet (forum post, July 6, 2026). Testnet still live: rpc.testnet.chain.robinhood.com returns chain ID 0xb626 = 46630.
3. June 30, 2025 Cannes announcement — CONFIRMED. GlobeNewswire release (June 30, 2025) confirms 'Robinhood Presents: To Catch a Token' in Cannes, 200+ US stock/ETF tokens for EU users launching on Arbitrum (One), L2 'based on Arbitrum' in development with planned migration.
4. Permissionless — CONFIRMED, and true in practice TODAY. Robinhood's mainnet PR uses both exact phrases ('permissionless Layer 2 blockchain built for financial services and tokenized real-world assets'; 'permissionless environment for builders to innovate seamlessly'). docs.robinhood.com/chain/deploy-smart-contracts/ gives standard Foundry/Hardhat instructions with no allowlist/approval mentioned. Behavioral proof: 13,900+ third-party contracts deployed in week one (CryptoBriefing) and the unaffiliated CASHCAT memecoin was permissionlessly deployed days after launch.
5. Chain IDs / endpoints / ETH gas — CONFIRMED by direct probes: mainnet RPC returns 4663, testnet RPC returns 46630; robinhoodchain.blockscout.com API live (536k addresses, 5.0M blocks, ETH as coin); explorer.testnet.chain.robinhood.com returns HTTP 200; docs list Alchemy endpoints (robinhood-mainnet.g.alchemy.com) and sequencer feed wss://feed.mainnet.chain.robinhood.com; native gas token ETH. Minor: the chainid.network registry (backing chainlist.org) currently contains only the TESTNET entry (46630, parent Sepolia, Arbitrum bridge); mainnet 4663 was verified via RPC directly rather than the registry.
6. Uniswap v2/v3/v4/UniswapX live — CONFIRMED. Uniswap blog post dated July 2, 2026 confirms all four and the exact quote 'primary public AMM on Robinhood Chain', day-one support (chain launched July 1; blog July 2).
7. Uniswap v4 deployment — CONFIRMED with the strongest possible evidence: official Uniswap deployments page lists Robinhood Chain among 18 mainnet v4 chains with PoolManager 0x8366a39cc670b4001a1121b8f6a443a643e40951 (plus PositionManager 0x58dae..., Quoter, StateView, Universal Router, canonical Permit2), AND I fetched the bytecode at that address via eth_getCode on the live RPC — a real deployed contract exists there.
8. $250M week-one / $500M 24h volume — CONFIRMED AS REPORTED but should be framed as a transient peak. CryptoBriefing (July 8, 2026) reports $250M+ in under a week and $500M 24h volume on July 8, 'highest-volume Uniswap deployment outside of Ethereum mainnet'; the figure traces to Uniswap founder Hayden Adams' post (also covered by Traders Union). Caveats from the same source: volume driven largely by WETH and memecoins (not stock tokens), and daily volumes reportedly settling into the tens of millions after the spike. 'Highest outside mainnet' = one-day peak snapshot, not a sustained ranking.
9. Launch ecosystem (Pleiades, Lighter $11M LIT, Earn ~7% USDG, Chainlink, Alchemy, BitGo) — CONFIRMED. The Block (July 1, 2026) confirms Pleiades proprietary AMM as 'primary prop trading venue', Lighter perps with $11M LIT commitment, Robinhood Earn ~7% APY on USDG for US users (powered by Morpho, insured via Lloyd's of London/RELM), plus Uniswap/Chainlink/Alchemy/BitGo. Official Chainlink PRNewswire release (July 1, 2026) confirms CCIP + Data Streams + Data Feeds live day one, Chainlink as 'official data and cross-chain oracle infrastructure'.
10. Stock Token structure — CONFIRMED. docs.robinhood.com/chain/stock-tokens/ confirms: standard ERC-20, freely transferable/composable; issuer Robinhood Assets (Jersey) Limited (Jersey reg. no. 162428); tokenized debt securities giving economic exposure with no legal/beneficial rights in underlying; primary issuance only via KYB'd Authorised Participants with BBVI as the only AP at launch; prohibited in US, restricted in Canada/UK/Switzerland (PR adds UAE + sanctioned jurisdictions); available in 120+ countries via Robinhood Wallet.
11. Bridging — CONFIRMED. Docs confirm canonical Arbitrum bridge plus additional cross-chain routes; Chainlink CCIP is the official cross-chain layer (PRNewswire).
12. CASHCAT / Tenev flip — CONFIRMED. Multiple independent outlets (CryptoBriefing July 8; Yahoo Finance; Odaily; KuCoin; CoinGape) confirm CASHCAT (name from Robinhood's original working name 'Cash Cat'), unaffiliated with Robinhood, LP burned, surged ~900–1,900% to ~$110M peak market cap (one source says briefly >$120M); Tenev dismissed memecoins on CNBC July 3 then posted favorably July 8 (exact wording varies by outlet: CryptoBriefing quotes 'works great for meme tokens'/'does not discriminate'; others quote 'Running memes works great too' — treat exact phrasing with caution). No formal third-party token restrictions found anywhere.
13. Arbitrum fee share — CONFIRMED via the official ArbitrumDAO factsheet forum post (July 6, 2026): 10% of protocol net revenue under the Arbitrum Expansion Program, split 8% DAO treasury / 2% Developer Guild.
14. 90-day promo — CONFIRMED. The Block (July 1, 2026): Robinhood covers gas fees for eligible users for the first 90 days plus zero fees on Lighter perpetuals during the period. (Note: promo is for eligible Robinhood Wallet users, not a chain-wide gas holiday — third-party RPC users pay normal gas; Blockscout shows nonzero gas prices ~0.07–0.3 gwei.)

BOTTOM LINE / CORRECTED PICTURE: The chain is genuinely live and producing ~100ms blocks as of July 9, 2026 (verified by direct RPC queries, not just press). It is genuinely permissionless for third-party deployment (docs + 13,900 contracts + unaffiliated CASHCAT as existence proof). Uniswap v4 is genuinely deployed (official docs + on-chain bytecode at the claimed PoolManager address). Corrections to apply: (a) the Feb testnet was initially partner-gated for participation despite 'public' branding; (b) the $500M/'highest outside mainnet' volume stat was a one-day, memecoin/WETH-driven peak that has since receded to tens of millions daily; (c) the 90-day gas promo covers eligible Robinhood Wallet users only; (d) chainlist's underlying registry currently lists only the testnet entry; (e) Tenev's July 8 quote wording differs across outlets. No claim was refuted.

##### keyFacts
- Direct RPC probe of https://rpc.mainnet.chain.robinhood.com on 2026-07-09 returned eth_chainId 0x1237 = 4663 and latest block 5,018,726 with a current (July 9, 2026) timestamp — chain live today (primary on-chain evidence)
- Measured block time: 5,000 most recent blocks spanned 503 seconds = ~100.6ms/block; Blockscout API (https://robinhoodchain.blockscout.com/api/v2/stats) reports average_block_time 101ms — confirms ~100ms claim empirically
- eth_getCode at 0x8366a39cc670b4001a1121b8f6a443a643e40951 on Robinhood Chain mainnet returns live contract bytecode; official Uniswap deployments page (https://developers.uniswap.org/docs/protocols/v4/deployments) lists this as the Robinhood Chain v4 PoolManager — Uniswap v4 deployment CONFIRMED on-chain
- Sequencer feed hostname feed.mainnet.chain.robinhood.com resolves via CNAME to customer-origin.offchainlabs.com — independent DNS evidence that Offchain Labs (Arbitrum) operates the chain infrastructure
- Robinhood mainnet PR (https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/, July 1, 2026) uses both exact phrases: 'permissionless Layer 2 blockchain built for financial services and tokenized real-world assets' and 'permissionless environment for builders to innovate seamlessly'
- docs.robinhood.com/chain/deploy-smart-contracts/ shows standard Foundry/Hardhat deployment with no allowlist or approval requirement; 13,900+ contracts deployed in week one per https://cryptobriefing.com/robinhood-chain-13900-contracts-deployed-mainnet/ — permissionless in practice
- Testnet RPC https://rpc.testnet.chain.robinhood.com returned chain ID 0xb626 = 46630 on 2026-07-09 (direct probe); testnet explorer https://explorer.testnet.chain.robinhood.com returns HTTP 200
- ArbitrumDAO official factsheet (https://forum.arbitrum.foundation/t/arbitrumdao-factsheet-robinhood-chain-mainnet-launch/31041, July 6, 2026) confirms 10% of protocol net revenue to Arbitrum under AEP (8% DAO treasury, 2% Developer Guild) and confirms testnet processed 200M+ transactions before July 1 mainnet launch
- Fortune (https://fortune.com/2026/02/10/robinhood-launches-test-version-of-its-own-blockchain/, Feb 10, 2026) nuance: testnet was 'publicly visible but restricted to a limited number of partners and participants' at launch — 'public testnet' overstates initial openness slightly
- Uniswap blog (https://blog.uniswap.org/robinhood-chain-is-live, July 2, 2026) confirms v2, v3, v4, and UniswapX live with the exact quote 'primary public AMM on Robinhood Chain', day-one support
- CryptoBriefing (https://cryptobriefing.com/robinhood-chain-500m-uniswap-volume/, July 8, 2026): $500M 24h Uniswap volume on July 8 and $250M+ in first week, 'highest-volume Uniswap deployment outside of Ethereum mainnet' (figure traces to Hayden Adams); CAVEAT: driven largely by WETH and memecoins, and daily volumes reportedly settled into tens of millions after the peak — a transient spike, not sustained ranking
- docs.robinhood.com/chain/stock-tokens/ confirms: standard ERC-20, freely transferable/composable; issuer Robinhood Assets (Jersey) Limited (reg. 162428); tokenized debt securities, economic exposure only, no legal/beneficial rights; primary issuance only via KYB'd Authorised Participants with BBVI the sole AP at launch; prohibited in US, restricted in Canada/UK/Switzerland (+UAE per PR); 120+ countries
- Official Chainlink PRNewswire release (https://www.prnewswire.com/news-releases/robinhood-chain-launches-and-adopts-chainlink-to-unlock-access-to-the-onchain-economy-for-millions-of-users-302816242.html, July 1, 2026): CCIP, Data Streams, and Data Feeds live day one; Chainlink is the 'official data and cross-chain oracle infrastructure'; release also confirms 'Arbitrum's Orbit technology'
- The Block (https://www.theblock.co/post/406918/..., July 1, 2026) confirms: Pleiades proprietary AMM as prop trading venue, Lighter perps with $11M LIT commitment, Robinhood Earn ~7% APY on USDG for US users (Morpho-powered, Lloyd's/RELM insured), Alchemy and BitGo integrations, and the 90-day gas-fee coverage for eligible users plus zero Lighter perp fees
- GlobeNewswire (June 30, 2025, https://www.globenewswire.com/news-release/2025/06/30/3107675/...) confirms original announcement at 'Robinhood Presents: To Catch a Token' in Cannes with 200+ US stock/ETF tokens for EU users launching on Arbitrum, L2 'based on Arbitrum' in development
- CASHCAT memecoin: multiple independent outlets (CryptoBriefing July 8, Yahoo Finance, KuCoin, CoinGape, Odaily) confirm third-party (unaffiliated, LP burned) deployment days after launch, ~900–1,900% surge, ~$110M peak market cap (briefly >$120M per some outlets); Tenev dismissed memecoins on CNBC July 3 then posted favorably July 8 — exact quote wording varies across outlets ('works great for meme tokens' vs 'Running memes works great too')
- Minor registry gap: chainid.network chains.json (backing chainlist.org) currently contains only Robinhood Chain TESTNET (46630, parent Sepolia, Arbitrum bridge); the mainnet 4663 entry is absent from that registry — mainnet chain ID was instead verified by direct RPC probe
- Docs (https://docs.robinhood.com/chain/connecting/) confirm all claimed endpoints: public RPCs, Alchemy robinhood-mainnet.g.alchemy.com, sequencer feeds wss://feed.{mainnet,testnet}.chain.robinhood.com, both explorers, native gas token ETH, 'built on Ethereum, using Ethereum blobs for data availability', canonical Arbitrum bridge + cross-chain routes
- Adversarial sweep for outages/halts/restrictions in July 2026 found none; main critique in press is philosophical (corporate-owned chains centralization concerns), not operational

##### sources
- https://rpc.mainnet.chain.robinhood.com (direct JSON-RPC probes, 2026-07-09)
- https://rpc.testnet.chain.robinhood.com (direct JSON-RPC probe, 2026-07-09)
- https://robinhoodchain.blockscout.com/api/v2/stats (2026-07-09)
- https://blog.arbitrum.io/robinhood-chain-mainnet/ (2026-07-01)
- https://robinhood.com/us/en/newsroom/robinhood-accelerates-global-expansion-robinhood-chain-mainnet-stock-tokens-agentic-trading/ (2026-07-01)
- https://robinhood.com/us/en/newsroom/robinhood-chain-launches-public-testnet/ (2026-02-10)
- https://fortune.com/2026/02/10/robinhood-launches-test-version-of-its-own-blockchain/ (2026-02-10)
- https://www.globenewswire.com/news-release/2025/06/30/3107675/0/en/Robinhood-Launches-Stock-Tokens-Reveals-Layer-2-Blockchain-and-Expands-Crypto-Suite-in-EU-and-US-with-Perpetual-Futures-and-Staking.html (2025-06-30)
- https://docs.robinhood.com/chain/connecting/
- https://docs.robinhood.com/chain/deploy-smart-contracts/
- https://docs.robinhood.com/chain/stock-tokens/
- https://blog.uniswap.org/robinhood-chain-is-live (2026-07-02)
- https://developers.uniswap.org/docs/protocols/v4/deployments
- https://www.theblock.co/post/406918/robinhood-chain-goes-live-mainnet-alongside-24-7-tokenized-stocks-lighter-perps-planned-crypto-agentic-trading (2026-07-01)
- https://www.prnewswire.com/news-releases/robinhood-chain-launches-and-adopts-chainlink-to-unlock-access-to-the-onchain-economy-for-millions-of-users-302816242.html (2026-07-01)
- https://forum.arbitrum.foundation/t/arbitrumdao-factsheet-robinhood-chain-mainnet-launch/31041 (2026-07-06)
- https://cryptobriefing.com/robinhood-chain-500m-uniswap-volume/ (2026-07-08)
- https://cryptobriefing.com/uniswap-250m-volume-robinhood-chain/ (2026-07)
- https://cryptobriefing.com/robinhood-ceo-embraces-memecoins-cashcat-chain/ (2026-07-08)
- https://cryptobriefing.com/robinhood-chain-13900-contracts-deployed-mainnet/ (2026-07)
- https://tradersunion.com/news/market-voices/show/2624779-robinhood-chain-uniswap-volume/ (2026-07)
- https://finance.yahoo.com/markets/crypto/articles/robinhood-chains-first-big-traction-155132893.html (2026-07)
- https://chainid.network/chains.json (registry backing chainlist.org, checked 2026-07-09)
**confidence:** high

--- Eintrag 2 ---
**key:** first-claim
**summary:** ADVERSARIAL VERDICT on "no meme-ETF-style basket token exists yet, so a new one would be the first":

(a) GLOBAL CLAIM: NOT DEFENSIBLE — falsified on both mechanism and branding. Independent search confirmed the listed competitors AND found products the list missed. Mechanism: SoSoValue MEME.ssi is a live, tradeable ERC-20 meme-basket index on Base (Uniswap v3, ~$0.17, ~$447K mcap, ~$29K/day volume, ATH Jan 17 2025) — independently re-verified on CoinGecko. Meme Index (MEMEX, Ethereum, TGE Apr 2025) and Base MemeIndexer DTF (BDTF, Reserve protocol folio of ~21 Base memecoins) also exist as prior basket tokens, plus Symmetry Finance generic basket infrastructure on Solana. Branding: the list MISSED "Meme ETF" (MEMEETF), a BNB Chain token live on PancakeSwap v2 since November 2023 that markets itself verbatim as the "World's first MemecoinETF" — a DAO-governed, claimed 1:1 asset-backed memecoin portfolio token with staking rewards (10,000+ holders by April 2024). So even the exact name "meme ETF coin" was claimed 2.5+ years ago. Additional missed items: Bitget "MemeETF" (a CEX spot-ETF-style meme-sector index product, preview-listed on CoinGecko), "The Meme Coins Index" (TOTAL) micro-cap token on Solana/Raydium, and BSKT (bskt.fi) as a broad Solana index-token precedent. Any unscoped "first" claim would be immediately debunkable and has been pre-claimed by at least three projects (MEMEETF 2023, MEMEX 2025 "World's First Decentralized Meme Coin Index", Truflation Oct 2024 "first tradable meme coin index").

(b) SCOPED TO ROBINHOOD CHAIN: PLAUSIBLY DEFENSIBLE BUT WEAK AND FRAGILE. Robinhood Chain (Arbitrum-based L2) mainnet launched July 1, 2026 and its memecoin scene is only days old: CoinGecko's "Robinhood Chain Meme" category lists just 5 tokens (CASHCAT ~$105M mcap, 4663, Feather, Diamond Hands, FIDEL) — all plain memecoins, no index/basket token found. So "first memecoin index token on Robinhood Chain" appears technically true as of July 9, 2026. Caveats: (1) the chain is ~8 days old, so the "first" is trivially shallow and reads as marketing spin; (2) the window may close within days — CASHCAT's 900-1,900% surge and CEO Tenev's July 8 pivot to embracing memecoins are drawing builders fast; (3) exhaustive negative verification on a permissionless chain is impossible — an unlisted index token could already exist. Recommend re-verifying immediately before any public claim and phrasing it narrowly and datedly.

(c) SCOPED TO UNISWAP V4 HOOKS: PLAUSIBLY OPEN BUT TECHNICALLY AWKWARD. Independent search of v4 hook projects through mid-2026 (Flaunch memecoin launchpad on Base with fee-routing/buyback hooks; EulerSwap; Angstrom) found no meme index/basket token implemented as a v4 hook, consistent with the original research. Caveats: (1) this is absence-of-evidence across 15+ chains where v4 is deployed — not provable; (2) conceptual mismatch: a v4 hook is pool-attached logic, not a token-issuance mechanism, so a "meme index as a v4 hook" claim invites the technical rebuttal that the index token itself is necessarily a separate vault/folio contract with hooks only handling fees/rebalancing — the claim must be phrased precisely (e.g., "first meme index token whose rebalancing/fee logic runs through Uniswap v4 hooks") to survive scrutiny.

BOTTOM LINE: reject the global "first meme ETF coin" claim outright (multiple live and dead predecessors, including one with the identical name since 2023); the two scoped claims are currently open niches but are narrow, time-fragile, and demand careful wording plus last-minute re-verification.

##### keyFacts
- Meme ETF (MEMEETF) — missed by the original research — is a BNB Chain token self-described as the 'World's first MemecoinETF... backed 1:1 by the asset it holds exactly like an ETF', DAO-governed with staking rewards, trading on PancakeSwap v2; its BNB/MemeETF PancakeSwap pair was added in November 2023 and it had 10,000+ holders by April 2024 — https://coinmarketcap.com/currencies/meme-etf/ , https://www.coinbase.com/price/meme-etf , https://coincodex.com/crypto/meme-etf , https://www.forbes.com/digital-assets/assets/meme-etf-memeetf/
- SoSoValue MEME.ssi independently re-verified as a live tradeable meme-basket index token on Base: $0.1677, $446,689 market cap, $29,250 24h volume, primary DEX Uniswap V3 (Base) MEME.SSI/USDC, ATH $1.13 on Jan 17 2025, ATL $0.1614 on Jun 30 2026; CoinGecko carries a GoPlus warning that the contract owner can disable sells/change fees/mint — https://www.coingecko.com/en/coins/meme-ssi
- Bitget operates a 'MemeETF' spot-ETF-style product tracking a mix of popular meme-sector tokens (exchange index product, preview-only on CoinGecko, not an on-chain token) — https://www.coingecko.com/en/coins/bitget-memeetf
- Base MemeIndexer DTF (BDTF) on Reserve protocol is confirmed by independent search as a live curated on-chain basket of Base memecoin communities with a $50K-liquidity listing minimum — https://www.coinbase.com/price/base-base-memeindexer-dtf-928a , https://www.forbes.com/digital-assets/assets/base-memeindexer-dtf-bdtf/ , https://app.reserve.org/
- Meme Index (MEMEX) was already marketed as the 'World's First DAO-Governed Memecoin Index' with four risk-tiered baskets (Titan, Moonshot, MidCap, Frenzy) — a second prior 'first' claim in this exact space — https://coinpedia.org/sponsored/worlds-first-dao-governed-memecoin-index-launches-with-4-categories/ , https://coinmarketcap.com/currencies/meme-index/
- 'The Meme Coins Index' (TOTAL) trades on Solana via Raydium as a micro-cap token claiming to represent total memecoin market cap — another obscure prior meme-index token — https://dexscreener.com/solana/dnajbm4d4urmkd3m3il8zkfjald7mjcfgoboawbtvuk
- BSKT (bskt.fi) is a live Solana-ecosystem index token with dynamic rebalancing and native liquidity across 27 Wormhole chains — a broad-crypto (not meme-specific) one-token-index precedent — https://www.bskt.fi/ , https://www.coingecko.com/en/coins/basket
- Robinhood Chain mainnet launched July 1, 2026 (Arbitrum-based L2); as of July 9, 2026 CoinGecko's 'Robinhood Chain Meme' category lists only 5 plain memecoins — Cash Cat/CASHCAT $104.7M, 4663 $2.6M, Feather $280.5K, Diamond Hands $239K, FIDEL $201.6K — with no index/basket token — https://www.coingecko.com/en/categories/robinhood-chain-meme , https://fintech.global/2026/07/03/robinhood-launches-robinhood-chain-mainnet-and-defi-suite/
- Robinhood Chain's memecoin scene is heating up fast: CASHCAT surged 900-1,900% to ~$110M peak market cap within 24 hours, and CEO Vlad Tenev publicly reversed from dismissing memecoins (July 3) to endorsing the chain for meme tokens (July 8) — meaning a 'first on Robinhood Chain' window could close within days — https://cryptobriefing.com/robinhood-ceo-embraces-memecoins-cashcat-chain/ , https://finance.yahoo.com/markets/crypto/articles/robinhood-chains-first-big-traction-155132893.html , https://thedefiant.io/news/blockchains/robinhood-chain-metrics-surge-as-the-network-leans-into-memecoins
- Uniswap v4 (live since Jan 31 2025, on 15+ chains by mid-2026) hosts memecoin hook projects like Flaunch (Base launchpad: fee-routing to creators, automated buybacks, no-sell windows; 2,135 tokens, $75.6M v4 volume) plus EulerSwap and Angstrom, but independent search found no meme index/basket token implemented as a v4 hook — https://www.dwf-labs.com/research/457-what-s-new-in-uniswap-v4-three-key-changes-and-two-new-protocols , https://blockworks.com/news/uniswap-v4-goes-live , https://docs.uniswap.org/contracts/v4/concepts/hooks
- No pure memecoin-basket ETP/ETF was found in European TradFi either: 21Shares' basket ETPs (HODL, HODLX) track top crypto assets by market cap, not memecoins, and no Valour meme-basket ETP was found — consistent with the original finding that TradFi meme products are single-coin (DOGE ETFs) or benchmarks only — https://www.21shares.com/en-eu/product/hodl , https://www.justetf.com/en/etf-profile.html?isin=CH0445689208 , https://www.marketvector.com/indexes/digital-assets/marketvector-meme-coin

##### sources
- https://coinmarketcap.com/currencies/meme-etf/
- https://www.coinbase.com/price/meme-etf
- https://coincodex.com/crypto/meme-etf
- https://www.forbes.com/digital-assets/assets/meme-etf-memeetf/
- https://www.coingecko.com/en/coins/meme-ssi
- https://www.coingecko.com/en/coins/bitget-memeetf
- https://www.coinbase.com/price/base-base-memeindexer-dtf-928a
- https://www.forbes.com/digital-assets/assets/base-memeindexer-dtf-bdtf/
- https://app.reserve.org/
- https://coinpedia.org/sponsored/worlds-first-dao-governed-memecoin-index-launches-with-4-categories/
- https://coinmarketcap.com/currencies/meme-index/
- https://dexscreener.com/solana/dnajbm4d4urmkd3m3il8zkfjald7mjcfgoboawbtvuk
- https://www.bskt.fi/
- https://www.coingecko.com/en/coins/basket
- https://www.coingecko.com/en/categories/robinhood-chain-meme
- https://fintech.global/2026/07/03/robinhood-launches-robinhood-chain-mainnet-and-defi-suite/
- https://cryptobriefing.com/robinhood-ceo-embraces-memecoins-cashcat-chain/
- https://finance.yahoo.com/markets/crypto/articles/robinhood-chains-first-big-traction-155132893.html
- https://thedefiant.io/news/blockchains/robinhood-chain-metrics-surge-as-the-network-leans-into-memecoins
- https://www.dwf-labs.com/research/457-what-s-new-in-uniswap-v4-three-key-changes-and-two-new-protocols
- https://blockworks.com/news/uniswap-v4-goes-live
- https://docs.uniswap.org/contracts/v4/concepts/hooks
- https://www.21shares.com/en-eu/product/hodl
- https://www.justetf.com/en/etf-profile.html?isin=CH0445689208
- https://www.marketvector.com/indexes/digital-assets/marketvector-meme-coin
**confidence:** high
