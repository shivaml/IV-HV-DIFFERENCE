# bsm-volatility-arbitrage: Exploiting the Black-Scholes Loophole

Let's be completely honest: 95% of trading strategies out there are total junk. I spent way too much time getting confused by retail indicators before realizing that if you want a real mathematical edge, you have to look at how quantitative desks actually trade. 

I was studying the Black-Scholes model for my university coursework and noticed a massive loophole. The math assumes volatility is a flat, peaceful line. In reality, it's a total roller coaster driven by human panic. This project is my attempt to code a system that exploits that exact market flaw.

---

## 📌 The Core Idea

When markets get hit, traders freak out and pay way too much money for options insurance. This drives Implied Volatility (IV) miles above the actual physical movement (Historical Volatility, or HV). That gap is called the **Variance Risk Premium (VRP)**. 

This script maps that spread. When the market throws a tantrum and the spread spikes past `+3`, we step in as the insurance provider, short the overvalued premium, and wait for things to calm down. When the market is dead quiet and sleeping on risk, the spread drops below `-3`. We buy dirt-cheap volatility and wait for the explosion. 

---

## 🛠️ What's Actually Happening in the Code

Instead of burning thousands of dollars on live option chain feeds, I engineered a workaround using synchronized volatility engines scaled by $\sqrt{252}$ so they can be compared apples-to-apples:

### 1. The Reality Check (Realized Vol)
It takes 20 days of closed bars (a standard trading month), figures out the daily log returns, and calculates the standard deviation. That's our annualized historical reality baseline:

$$\text{Realized Vol} = \sigma(\ln(C_t / C_{t-1})) \times \sqrt{252}$$

### 2. The Sentiment Tracker (IV Proxy)
To simulate the options market, I took a relative 14-day ATR, divided it by the close price, and smoothed it with a 10-day EMA. This reacts twice as fast as the historical baseline, giving us a killer proxy for options market spikes without needing the raw option chains:

$$\text{IV Proxy} = \text{EMA}\left(\frac{\text{ATR}(14)}{\text{Close}} \times \sqrt{252}, 10\right)$$

### 3. The Spread Logic
We isolate the raw variance premium points: 

$$\text{Spread} = (\text{IV Proxy} - \text{Realized Vol}) \times 100$$

---

## 🚦 Execution Matrix
Spread Spikes High (> +3.0)  -->  Options Overpriced  -->  SHORT Volatility
--------------------------------------------------------------------------
                              [ Mean Baseline = 0 ]
--------------------------------------------------------------------------
Spread Drops Low (< -3.0)   -->  Options Underpriced -->  LONG Volatility
* 🔴 **Short Premium (Spread > +3.0):** Overpriced regime. The options market is charging an inflated "fear tax." The strategy enters a short position to harvest premium decay.
* 🟢 **Long Premium (Spread < -3.0):** Underpriced regime. Market complacency has left options underpriced relative to physical history. The strategy enters a long position to capture the volatility expansion.
* 🎯 **The Target:** We don't use fixed target coordinates. Exits fire when the spread line cross-reverts over the **0 Mean Baseline**, signaling that mispricing has resolved back to historical equilibrium.
* ⏳ **The Expiry Simulator:** Because options contracts run on weekly boundaries, I added a calendar timer (`time("W")`) that forces all positions flat on Monday morning. No weekend gap surprises.

---

## 🛡️ Keeping the Engine from Blowing Up

* **Capital Allocation:** I'm deploying **100% of available equity** on these trades to let the capital compound aggressively. 
* **The Price Safety Net:** Because of the heavy position sizing, risk management had to be absolutely bulletproof. Originally, I tried using standard daily cash stops, but they completely ruined the P&L—they kept panic-cutting trades during normal intraday noise right before the market recovered, turning winning ideas into permanent losses. 

To fix that, I built a hard **3% price-based stop-loss** directly into the underlying asset's price via `strategy.exit()`. If a catastrophic black swan happens and the index rips 3% against us, the system overrides everything and pulls the plug. Otherwise, it gives the volatility spread the exact room it needs to mean-revert back to 0:
* If short, an underlying price expansion of **+3%** cuts the trade.
* If long, an underlying price collapse of **-3%** cuts the trade.

---

## 💻 Tech Stack & Targets

* **Languages & Tools:** Pine Script v5 (Prototyping) & Python 3.x (`pandas`, `numpy`, `pandas-ta`)
* **Data API:** `yfinance` for fast, vectorized daily array backtesting.
* **Target Segments:** High-liquidity indexes like the **Nifty 50** and **S&P 500** where spread pricing integrity is highly stable.

---

## 📈 Roadmap & Core Objectives
* [x] Script native indicators and conditional execution architecture in TradingView.
* [x] Port strategy parameters to a vectorized Python script for heavy capital stress-testing (the returns here are honestly crazy).
* [ ] Integrate raw option chain data pipelines via live API hooks to eliminate the need for an ATR proxy.
* [ ] Build automated Delta-Hedging modules to dynamically balance underlying equity positions for absolute directional neutrality.

---

If you're into quantitative finance or financial engineering, check out the code and hit me up—I'd love to get some feedback and talk shop on how to optimize the delta-hedging layers.

*Disclaimer: Don't blow up your account. This is for research and quantitative modeling modeling illustration purposes. It is not financial advice.*