/* ============================================================
   mETF website MVP — client-side logic
   - Live prices from DexScreener (CORS-enabled public API)
   - Graceful fallback to cached numbers baked in below
   - No frameworks, no build step
   ============================================================ */
(function () {
  "use strict";

  var WEIGHT = 0.20; // equal weight, 5 x 20%
  var REFRESH_MS = 60000; // re-fetch live prices every 60s
  var FETCH_TIMEOUT_MS = 9000;

  // Cached fallback numbers (snapshot 2026-07-09, DexScreener).
  // Used when the live fetch fails; marked as "cached" in the UI.
  var TOKENS = [
    {
      symbol: "CASHCAT", name: "Cash Cat",
      address: "0x020bfC650A365f8BB26819deAAbF3E21291018b4",
      color: "#F0B429",
      fallback: { priceUsd: 0.1103, change24h: 25.9, liquidityUsd: 6617462 }
    },
    {
      symbol: "DIH", name: "Dog In Hood",
      address: "0x17bb0C898254406b1Ea2e8E99B0C263e26c9E4a4",
      color: "#5B8DEF",
      fallback: { priceUsd: 0.003312, change24h: -26.1, liquidityUsd: 253211 }
    },
    {
      symbol: "ARROW", name: "Arrow",
      address: "0xf2915d1e3C1B0c769d0c756Ec43F1c1f6c99cD03",
      color: "#2BB596",
      fallback: { priceUsd: 2.65, change24h: 162, liquidityUsd: 346946 }
    },
    {
      symbol: "MARIAN", name: "Lady Marian",
      address: "0x01637b14B7378B99dE75A64d50656d98488D9a4d",
      color: "#A78BFA",
      fallback: { priceUsd: 0.002128, change24h: 172, liquidityUsd: 224911 }
    },
    {
      symbol: "4663", name: "4663",
      address: "0xd4052415613B34Af236024B895574c467f65b6dD",
      color: "#F472B6",
      fallback: { priceUsd: 0.001552, change24h: -9.0, liquidityUsd: 179998 }
    }
  ];

  var JOKES = [
    "“This is not an ETF. This is five dogs in a trenchcoat.”",
    "“Past performance is no guarantee of future memes.”",
    "“Diversified, in the sense that all five can go to zero independently.”",
    "“Not financial advice. Honestly, barely advice at all.”",
    "“A rollercoaster with a seatbelt. The bar is down. Keep arms inside.”",
    "“The vault can't rug you. The market absolutely can.”",
    "“We promise nothing except that we can't touch your coins. Really, that's the whole promise.”"
  ];

  // ---------- state ----------

  var state = TOKENS.map(function (t) {
    return {
      symbol: t.symbol,
      name: t.name,
      address: t.address,
      color: t.color,
      priceUsd: t.fallback.priceUsd,
      change24h: t.fallback.change24h,
      liquidityUsd: t.fallback.liquidityUsd,
      live: false
    };
  });

  var currentAmount = 100;

  // ---------- helpers ----------

  function isPosNum(n) {
    return typeof n === "number" && isFinite(n) && n > 0;
  }

  function toNum(v) {
    var n = typeof v === "string" ? parseFloat(v) : v;
    return (typeof n === "number" && isFinite(n)) ? n : null;
  }

  function formatPrice(p) {
    if (!isPosNum(p)) return "—";
    if (p >= 1000) return "$" + p.toLocaleString("en-US", { maximumFractionDigits: 0 });
    if (p >= 1) return "$" + p.toFixed(2);
    if (p >= 0.0001) {
      // 4 significant digits, no exponential notation
      var s = p.toPrecision(4);
      if (s.indexOf("e") !== -1) s = Number(s).toFixed(10).replace(/0+$/, "");
      return "$" + s;
    }
    return "$" + p.toFixed(8).replace(/0+$/, "");
  }

  function formatTokenAmount(n) {
    if (typeof n !== "number" || !isFinite(n) || n <= 0) return "0";
    if (n >= 1e15) return n.toExponential(2);
    if (n >= 1000) return Math.round(n).toLocaleString("en-US");
    if (n >= 1) return n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    var s = n.toPrecision(3);
    if (s.indexOf("e") !== -1) s = Number(s).toFixed(10).replace(/0+$/, "");
    return s;
  }

  function formatCompactUsd(n) {
    if (typeof n !== "number" || !isFinite(n) || n < 0) return "—";
    if (n >= 1e9) return "$" + (n / 1e9).toFixed(1) + "B";
    if (n >= 1e6) return "$" + (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return "$" + Math.round(n / 1e3) + "K";
    return "$" + Math.round(n);
  }

  function formatUsdPlain(n) {
    if (typeof n !== "number" || !isFinite(n)) return "$0.00";
    return "$" + n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function formatChange(c) {
    var n = toNum(c);
    if (n === null) return { text: "—", cls: "flat" };
    var sign = n > 0 ? "+" : "";
    var cls = n > 0 ? "up" : (n < 0 ? "down" : "flat");
    return { text: sign + n.toFixed(1) + "% (24h)", cls: cls };
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  // ---------- live data (DexScreener) ----------

  function fetchWithTimeout(url, ms) {
    if (typeof AbortController === "undefined") {
      return fetch(url, { mode: "cors" });
    }
    var ctrl = new AbortController();
    var timer = setTimeout(function () { ctrl.abort(); }, ms);
    return fetch(url, { mode: "cors", signal: ctrl.signal }).then(
      function (res) { clearTimeout(timer); return res; },
      function (err) { clearTimeout(timer); throw err; }
    );
  }

  function pickBestPair(pairs, tokenAddress) {
    if (!Array.isArray(pairs)) return null;
    var addrLower = tokenAddress.toLowerCase();
    var best = null;
    var bestLiq = -1;
    for (var i = 0; i < pairs.length; i++) {
      var p = pairs[i];
      if (!p || typeof p !== "object") continue;
      if (p.chainId !== "robinhood") continue;
      var base = p.baseToken;
      if (!base || typeof base.address !== "string") continue;
      if (base.address.toLowerCase() !== addrLower) continue;
      var liq = (p.liquidity && toNum(p.liquidity.usd)) || 0;
      if (liq > bestLiq) { bestLiq = liq; best = p; }
    }
    return best;
  }

  function fetchToken(token) {
    var url = "https://api.dexscreener.com/latest/dex/tokens/" + token.address;
    return fetchWithTimeout(url, FETCH_TIMEOUT_MS)
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (data) {
        var pair = pickBestPair(data && data.pairs, token.address);
        if (!pair) throw new Error("no matching pair");
        var price = toNum(pair.priceUsd);
        if (!isPosNum(price)) throw new Error("bad price");
        var change = pair.priceChange ? toNum(pair.priceChange.h24) : null;
        var liq = pair.liquidity ? toNum(pair.liquidity.usd) : null;
        return { priceUsd: price, change24h: change, liquidityUsd: liq };
      });
  }

  function loadLiveData() {
    var jobs = state.map(function (t) {
      return fetchToken(t).then(
        function (d) {
          t.priceUsd = d.priceUsd;
          if (d.change24h !== null) t.change24h = d.change24h;
          if (d.liquidityUsd !== null) t.liquidityUsd = d.liquidityUsd;
          t.live = true;
        },
        function () {
          t.live = false; // keep cached fallback values
        }
      );
    });
    return Promise.all(jobs).then(function () {
      renderBasket();
      renderSplit(currentAmount, true);
      renderStatus();
    });
  }

  // ---------- rendering ----------

  function renderStatus() {
    var statusEl = document.getElementById("data-status");
    if (!statusEl) return;
    var liveCount = state.filter(function (t) { return t.live; }).length;
    statusEl.textContent = "";
    var dot = el("span", "dot " + (liveCount === state.length ? "dot-teal" : "dot-cached"));
    dot.setAttribute("aria-hidden", "true");
    statusEl.appendChild(dot);
    var time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    var msg;
    if (liveCount === state.length) {
      msg = "Live prices via DexScreener · updated " + time;
    } else if (liveCount > 0) {
      msg = "Live prices for " + liveCount + "/" + state.length + " coins · rest cached · " + time;
    } else {
      msg = "Live feed unreachable — showing cached prices (snapshot Jul 9, 2026)";
    }
    statusEl.appendChild(document.createTextNode(msg));
  }

  function buildSplitRows() {
    var wrap = document.getElementById("split-bars");
    if (!wrap) return;
    wrap.textContent = "";
    state.forEach(function (t, i) {
      var row = el("div", "split-row");

      var sym = el("div", "split-symbol", t.symbol);
      sym.style.color = t.color;

      var track = el("div", "split-track");
      var fill = el("div", "split-fill");
      fill.style.setProperty("--fill-color", t.color);
      fill.style.setProperty("--delay", (i * 0.12) + "s");

      var info = el("div", "split-info");
      var usd = el("span", "split-usd");
      usd.setAttribute("data-role", "usd");
      var amount = el("span", "split-amount");
      amount.setAttribute("data-role", "amount");
      info.appendChild(usd);
      info.appendChild(amount);

      track.appendChild(fill);
      track.appendChild(info);
      row.appendChild(sym);
      row.appendChild(track);
      row.setAttribute("data-symbol", t.symbol);
      wrap.appendChild(row);
    });
  }

  function renderSplit(amount, pulse) {
    var wrap = document.getElementById("split-bars");
    var summary = document.getElementById("split-summary");
    if (!wrap) return;

    var valid = typeof amount === "number" && isFinite(amount) && amount > 0;
    var perCoin = valid ? amount * WEIGHT : 0;
    var parts = [];

    state.forEach(function (t) {
      var row = wrap.querySelector('[data-symbol="' + t.symbol + '"]');
      if (!row) return;
      var usdEl = row.querySelector('[data-role="usd"]');
      var amountEl = row.querySelector('[data-role="amount"]');
      var tokens = (valid && isPosNum(t.priceUsd)) ? perCoin / t.priceUsd : 0;
      var amountText = valid ? (formatTokenAmount(tokens) + " " + t.symbol) : "—";

      if (usdEl) usdEl.textContent = valid ? formatUsdPlain(perCoin) + " →" : "";
      if (amountEl) {
        amountEl.textContent = amountText;
        if (pulse) {
          amountEl.classList.remove("pulse");
          // force reflow so the animation can replay
          void amountEl.offsetWidth;
          amountEl.classList.add("pulse");
        }
      }
      if (valid && tokens > 0) {
        parts.push(formatTokenAmount(tokens) + " " + t.symbol);
      }
    });

    if (summary) {
      summary.textContent = "";
      if (valid && parts.length === state.length) {
        var lead = el("span", "own-lead", "You would own: ");
        summary.appendChild(lead);
        parts.forEach(function (p, i) {
          if (i > 0) summary.appendChild(document.createTextNode(" + "));
          summary.appendChild(el("span", "own-token", p));
        });
        summary.appendChild(document.createTextNode(" — all held in one on-chain vault, and your mETF is the claim check."));
      } else if (!valid) {
        summary.appendChild(el("span", "own-lead", "Enter an amount above zero to see your split."));
      }
    }
  }

  function renderBasket() {
    var grid = document.getElementById("basket-grid");
    if (!grid) return;
    grid.textContent = "";

    state.forEach(function (t) {
      var card = document.createElement("a");
      card.className = "coin-card";
      card.href = "https://dexscreener.com/robinhood/" + t.address;
      card.target = "_blank";
      card.rel = "noopener noreferrer";
      card.style.setProperty("--coin-color", t.color);
      card.setAttribute("aria-label", t.name + " (" + t.symbol + ") on DexScreener");

      var head = el("div", "coin-head");
      var sym = el("span", "coin-symbol", t.symbol);
      sym.style.color = t.color;
      head.appendChild(sym);
      head.appendChild(el("span", "coin-weight", "20%"));
      card.appendChild(head);

      card.appendChild(el("div", "coin-name", t.name));
      card.appendChild(el("div", "coin-price", formatPrice(t.priceUsd)));

      var ch = formatChange(t.change24h);
      card.appendChild(el("div", "coin-change " + ch.cls, ch.text));

      var liqText = "Liquidity " + formatCompactUsd(t.liquidityUsd) + (t.live ? "" : " (cached)");
      card.appendChild(el("div", "coin-liq", liqText));

      card.appendChild(el("span", "coin-link", "DexScreener ↗"));
      grid.appendChild(card);
    });
  }

  // ---------- input handling ----------

  function parseAmount(raw) {
    if (typeof raw !== "string") return null;
    var cleaned = raw.replace(/[^0-9.]/g, "");
    if (cleaned === "") return null;
    var n = parseFloat(cleaned);
    if (!isFinite(n) || n < 0) return null;
    if (n > 1e12) n = 1e12; // sanity cap
    return n;
  }

  function initInput() {
    var input = document.getElementById("amount-input");
    if (!input) return;
    input.addEventListener("input", function () {
      var n = parseAmount(input.value);
      currentAmount = (n === null) ? 0 : n;
      renderSplit(currentAmount, true);
    });
    input.addEventListener("blur", function () {
      var n = parseAmount(input.value);
      if (n === null || n === 0) {
        input.value = "100";
        currentAmount = 100;
        renderSplit(currentAmount, true);
      }
    });
  }

  // ---------- joke disclaimer ----------

  function initJokes() {
    var btn = document.getElementById("joke-disclaimer");
    if (!btn) return;
    var idx = 0;
    btn.addEventListener("click", function () {
      idx = (idx + 1) % JOKES.length;
      btn.textContent = "";
      btn.appendChild(document.createTextNode(JOKES[idx]));
      var hint = el("span", "joke-hint", "(click for another disclaimer)");
      btn.appendChild(hint);
    });
  }

  // ---------- proof of backing (live from the testnet vault) ----------

  var TESTNET_RPC = "https://rpc.testnet.chain.robinhood.com";
  var TESTNET_VAULT = "0x9f3b1db7e04f44a2f39688e51bf20e0ce23c5746";
  var TESTNET_METF = "0xd891a93ad59acab24e650ac50b9884308448e9be";
  // Testnet basket coins (all 18 decimals). Mainnet addresses replace these at launch.
  var TESTNET_COINS = [
    { sym: "CASHCAT", addr: "0xdcdcce13055783dfe98c988af069b7899912102d" },
    { sym: "DIH", addr: "0xbaa08c22dfa0ab688a7cc249c5f0f7bdc05fbf10" },
    { sym: "ARROW", addr: "0x50176d7eea998cbe4a6076bd7481afbca8639f64" },
    { sym: "MARIAN", addr: "0x4bdf717324de53debf318208eeba2a528aa63d4f" },
    { sym: "4663", addr: "0x95da84227ef8e08715095a4a38cb44bf115a3d15" }
  ];

  function rpcCall(to, data) {
    return fetch(TESTNET_RPC, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "eth_call", params: [{ to: to, data: data }, "latest"] })
    }).then(function (r) { return r.json(); }).then(function (j) {
      if (!j || j.error || !j.result) throw new Error("rpc");
      return BigInt(j.result);
    });
  }

  function fmtUnits(bi) {
    // 18-decimal -> human number with thousands separators, no fake precision
    var whole = bi / 1000000000000000000n;
    return Number(whole).toLocaleString("en-US");
  }

  function loadBacking() {
    var badge = document.getElementById("backing-badge");
    var line = document.getElementById("backing-line");
    var note = document.getElementById("backing-note");
    if (!line) return Promise.resolve();

    var balSel = "0x70a08231000000000000000000000000" + TESTNET_VAULT.slice(2).toLowerCase();
    var supplyP = rpcCall(TESTNET_METF, "0x18160ddd"); // totalSupply()
    var balPs = TESTNET_COINS.map(function (c) { return rpcCall(c.addr, balSel); });

    return Promise.all([supplyP, Promise.all(balPs)]).then(function (res) {
      var supply = res[0];
      var bals = res[1];
      if (supply === 0n) throw new Error("no supply");
      var parts = TESTNET_COINS.map(function (c, i) {
        var perToken = (bals[i] * 1000000000000000000n) / supply; // coins per 1 mETF, 18dp
        return fmtUnits(perToken) + " " + c.sym;
      });
      line.textContent = "1 mETF is backed by " + parts.join(" + ");
      if (note) note.textContent = "Computed from the vault's real balances ÷ mETF total supply, this second. Testnet figures.";
      if (badge) { badge.textContent = "live · testnet"; badge.className = "backing-badge ok"; }
    }).catch(function () {
      line.textContent = "1 mETF is backed by an equal-weight basket of five coins, held in the vault.";
      if (note) note.textContent = "Live testnet read unavailable right now — verify directly on the explorer.";
      if (badge) { badge.textContent = "explorer"; badge.className = "backing-badge"; }
    });
  }

  // ---------- init ----------

  function init() {
    try {
      buildSplitRows();
      renderBasket();
      renderSplit(currentAmount, false);
      renderStatus();
      initInput();
      initJokes();
      if (typeof fetch === "function") { loadBacking().catch(function () {}); }
    } catch (e) {
      // never let a render bug take down the whole page
      if (window.console && console.error) console.error("init error:", e);
    }

    if (typeof fetch === "function") {
      loadLiveData().catch(function () { /* fallbacks already rendered */ });
      setInterval(function () {
        loadLiveData().catch(function () { /* keep last good data */ });
      }, REFRESH_MS);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
