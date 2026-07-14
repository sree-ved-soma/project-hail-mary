# Project-hail-mary

Designed, backtested, and deployed a fully automated intraday algorithmic trading system on BANKBEES ETF using the Zerodha Kite Connect API, running on real capital . The system was built end-to-end in 20 days and has been live trading since June 2026.

Strategy Development: Implemented an Opening Range Breakout (ORB) strategy trading exclusively on Tuesday, Wednesday, and Friday with a 1:1 risk-reward ratio, 2:30 PM signal cutoff, and 3:15 PM force close to avoid overnight risk.

Backtesting: Backtested across 2 years of real market data via Kite Connect API covering 165 trades, achieving approximately 32.8% average annual return.

Deployment & Architecture: Deployed on DigitalOcean cloud server with a 10-second heartbeat loop, crash recovery system, lock file to prevent dual instances, Telegram real-time alerts, and nohup background execution.

Risk Management: Implemented a quad 4-step trailing stop loss system with MIS 4.8x leverage, automatic position resumption after crash recovery, and a firm rule against adding new features before trading days.
