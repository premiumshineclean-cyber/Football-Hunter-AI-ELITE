# Football Hunter AI ELITE — Discord Arabic Edition

This repository contains only the Discord Arabic-first football research and analysis application.

## التركيب السريع على Linux

```bash
./install.sh            # بيئة Python + المكتبات + .env + قاعدة البيانات + الاختبارات
./install.sh --system   # نفس الشيء مع تثبيت tesseract لقراءة صور التذاكر (يحتاج sudo)
./run_all.sh            # تشغيل البوت والتطبيق (المنفذ PORT من .env، وإلا 8080)
./start.sh              # التطبيق فقط على http://localhost:8082/app (أو PORT من .env)
./stop.sh               # إيقاف
./update.sh             # تحديث لآخر نسخة من GitHub وإعادة التشغيل، مع رجوع تلقائي إذا فشل التشغيل
```

تثبيت جاء من ملف ZIP (بدون `.git`) يتحول مرة واحدة إلى نسخة git مع الحفاظ على `.env` وقاعدة البيانات والسجلات:
`bash <نسخة جديدة>/scripts/upgrade.sh ~/Football-Hunter-AI-ELITE`، وبعدها يكفي `./update.sh`.

## الجديد (ديسمبر 2026)

- **تطبيق الويب `/app`** أعيد تصميمه: الرئيسية، المباريات، التحليلات، الأدوات (ماسح القيمة، حاسبة الأودز،
  فحص قبل الرهان)، وسجل الأداء والأخبار. يعمل على الموبايل ويُثبَّت كتطبيق (PWA).
- **مجلد `football/`** أدوات البحث: مصادر football-data.co.uk، ماسح القيمة، سجل الرهانات مع CLV، مراقب الأخبار.
- **`/bridge/health`** فحص حياة بدون مفتاح لـ Railway وDocker.
- التفاصيل الكاملة والملفات المتأثرة: [`docs/CHANGES_2026-12.md`](docs/CHANGES_2026-12.md).

## Current capabilities
- Arabic Discord slash-command menu with emoji labels.
- Fixtures/results ingestion from football-data.org. PinnFeed supplies soccer odds.
- Existing Poisson/Dixon-Coles and Elo model, probability estimates, fair-odds calculations, candidate filtering and historical performance metrics. `/simulate` runs 20,000 reproducible scoreline simulations from the fitted score matrix; `/teamdna` summarizes recent form, home/away splits, scoring and defensive rates.
- `/highestprobability` returns up to 10 high-probability selections ranked by conservative lower-bound probability and data reliability. `/bestvalue` is a separate list of up to 10 selections requiring fresh real bookmaker odds and conservative EV >= +3%; neither list pads missing evidence. Both refresh upcoming fixtures and odds on demand. `/ticket`, `/valuebets`, and `/smartbuilder` remain available. Smart Builder filters by risk, number of distinct matches, time window (1–3 days), and market group; it returns up to three candidate cards or a clearly-labelled statistical watchlist when fresh prices are missing.
- `/uclcards` researches tomorrow's UEFA Champions League fixtures only and returns up to three strict accumulator cards with combined decimal odds of 50.00+; it refuses to pad a card when evidence is weak. Daily posting runs after 18:00 Europe/Amsterdam when `UCL_CARDS_CHANNEL_ID` is configured. If real odds are missing, the bot returns a clearly-labelled statistical watchlist (not a betting coupon/value bet) instead of an empty response; if historical samples are insufficient, it explains the specific missing-data reason and next diagnostic step.
- `/lineups` and `/injuries` show classified public news headlines (source, trust and date) for both teams; they are labelled unverified, and missing headlines are never presented as "no injuries".
- Bet-slip OCR with Arabic confirmation controls, saved history and descriptive loss-pattern review via `/upload`, `/history`, and `/lossreview`.
- Data-source status via `/sources`; menu via `/menu`.
- Manual-only betting. The bot never places bets or requests bookmaker credentials.

## Free-first setup (target budget €0–15/month)
1. Create a football-data.org account and add `FOOTBALL_DATA_API_KEY`: https://www.football-data.org/client/register
2. Add `PINNFEED_KEY` for soccer odds from PinnFeed: https://pinnfeed.io/
3. Set `DISCORD_TOKEN`, `DATABASE_URL`, and optionally `DISCORD_ALLOWED_USER_IDS`.
4. Free sources that need no key are on by default: football-data.co.uk (two seasons of results, closing prices, Pinnacle/Bet365/market prices), ClubElo ratings and public news RSS.
5. Optional: `ODDS_API_KEY` from https://the-odds-api.com for dozens of bookmakers per fixture (free tier: 500 credits/month; the default 24h cache keeps usage inside it).
6. After the first deploy, an allow-listed admin runs `/syncall` once to import history and prices immediately instead of waiting for the 6-hour schedule.

## Environment variables
- `DISCORD_TOKEN` — Discord bot token (secret).
- `DISCORD_ALLOWED_USER_IDS` — optional comma-separated Discord user IDs.
- `DATABASE_URL` — Railway PostgreSQL recommended for persistent data.
- `FOOTBALL_DATA_API_KEY` — fixture/results source.
- `PINNFEED_KEY` — PinnFeed soccer odds source; required for priced UCL cards.
- `UCL_CARDS_CHANNEL_ID` — optional Discord text-channel ID where tomorrow's UCL research cards are automatically posted once daily after 18:00 Amsterdam time.
- `MAX_DATA_AGE_HOURS` — maximum accepted age for odds/candidate data (default 24).
- `OCR_MIN_CONFIDENCE` — OCR confidence threshold (default 60).
- `ODDS_API_KEY` — optional The Odds API key; `ODDS_API_SPORTS`, `ODDS_API_REGIONS` (default `eu,uk`), `ODDS_API_MARKETS` (default `h2h,totals`), `ODDS_API_RESERVE` (credits never spent, default 50), `ODDS_API_MIN_INTERVAL_HOURS` (cache, default 24).
- `ODDSPAPI_KEY` — optional OddsPapi key (free: 250 requests/month, all bookmakers). `ODDSPAPI_BOOKMAKERS` (default `bet365,1xbet,sbobet`; Pinnacle is `pinnacle+30`), `ODDSPAPI_TOURNAMENTS` (up to five `category/slug` pairs or numeric IDs per call), `ODDSPAPI_MIN_INTERVAL_HOURS` (default 12), `ODDSPAPI_RESERVE` (requests never spent, default 20). One refresh costs one request per bookmaker (default 3), about 180 requests a month at the default interval; the remaining quota is read from the free `/v4/account` endpoint before every refresh.
- `FOOTBALL_DATA_UK_ENABLED` (default true), `FOOTBALL_DATA_UK_LEAGUES` (division codes such as `E0,SP1,D1,I1,F1,N1,P1,SC0`; extra countries such as `BRA,USA,JPN` are also accepted), `FOOTBALL_DATA_UK_HISTORY_SEASONS` (default 2).
- `CLUBELO_ENABLED`, `NEWS_ENABLED` (default true) — independent Elo model and team news.
- `ODDS_REFRESH_MINUTES` — price refresh interval between full syncs (default 60, minimum 10).
- `WEB_EXTRACT_ENABLED` (default true, admin-only command), `WEB_EXTRACT_ALLOWED_DOMAINS` (optional comma-separated allowlist), `WEB_EXTRACT_MAX_BYTES` (default 3,000,000).
- `STRONGEST_MIN_SCORE` (default 65), `STRONGEST_MIN_CONSERVATIVE_EV` (default 0.02), `STRONGEST_MIN_PROBABILITY` (default 0.60) — strict filters of `/strongest`.
- `ALERTS_CHANNEL_ID` — optional channel where new elite (💎, strength ≥ 80) selections are posted once each.

## Commands

- Start/help: `/start`, `/help`, `/menu` (interactive category selector), `/ask`
- Intelligence engine: `/strongest mode days league limit`, `/matchreport fixture_id`, `/market fixture_id`, `/sharpvalue`, `/arbitrage`, `/movers`, `/record days` (audited track record), `/accuracy` (model accuracy and automatic calibration vs the market), `/steam hours` (sudden sharp-line moves and their audited record), `/dashboard` (link to the web performance page), `/corners fixture_id` (corner & card statistics), `/slim_kaart_builder`, `/daily_elite`, `/correct_score`, `/unibet`, `/league_monitor`, `/halves fixture_id` (first/second half markets), `/deep_match fixture_id` (every engine in one report), `/learning_memory` (your saved bets vs real results), `/team_intelligence team` (full team profile)
- External intelligence: `/news team`, `/injuries fixture_id`, `/lineups fixture_id`, `/elo team`, `/webextract url` (admins)
- Tools: `/oddscalc`, `/stakecalc`, `/backtest` (now with ROI against closing prices), `/syncall` (admins)
- Fixtures: `/today`, `/tomorrow`, `/live`, `/searchmatch match_name`, `/simulate fixture_id`, `/teamdna team`
- Analysis: `/analyze fixture_id`, `/agents fixture_id`, `/backtest`
- Opportunity hunters: `/hunter`, `/drawhunter`, `/goalshunter`, `/topopportunities`, `/highestprobability` (top 10 probability), `/bestvalue` (top 10 conservative value), `/valuebets`
- Ticket building: `/ticket risk size`, `/smartbuilder risk size days market_group`, `/uclcards`
- Team data: `/lineups fixture_id`, `/injuries fixture_id`
- Ticket history: `/upload image`, `/history`, `/performance`, `/lossreview`
- System/data: `/sources`, `/debugdata`, `/refresh`, `/syncall`

The command directory lives in `football_hunter/catalog.py`; `/help` and `/menu` are generated from it and a test fails if a registered command is missing from it.


## Important limits
- `/today` and `/tomorrow` use Europe/Amsterdam calendar days, including daylight-saving changes. Match times are displayed in that timezone; timestamps are stored in UTC.
- Fixture commands query configured sources on demand and distinguish an empty response from an unavailable source. `/debugdata` shows connection and database state without exposing keys. `/refresh` is limited to IDs explicitly listed in `DISCORD_ALLOWED_USER_IDS`; an empty list disables manual refresh.
- The configured fixture and odds sources are queried independently. Coverage and error reporting depend on each provider and subscription. Responses are cached in memory. Source failures may leave an incomplete list.
- Identical team, league and kickoff records from different providers are grouped in the match display. They are still stored as separate source records; different provider names for the same competition or team may prevent grouping. Source IDs remain intact.
- Scheduled syncing fetches current fixtures, 60 days of football-data.org history and (once a day) up to two seasons of football-data.co.uk results with closing prices. Odds from every provider are matched to known fixtures through cross-source team identity and kickoff time; ambiguous matches are skipped and counted in `/debugdata`.
- Historical match predictions only use results fetched no later than the target kickoff. Since the database does not retain historical snapshots, this is a conservative filter rather than a complete leakage-safe backtesting system.
- "All leagues" means all competitions available from the configured provider and subscription. Coverage and request availability are determined by the live provider response and your account.
- Lineups, injuries, statistics and odds availability varies by competition, season, and provider response.
- If a source has no data, the bot reports that it is unavailable; it must not infer that no injury exists simply because the provider returned no injury record.
- `/lossreview` summarizes saved losing selections by market and odds band. It is descriptive, not proof of why a match was lost. Tactical diagnosis requires verified match statistics and context.
- OCR extracts text from images; the user must confirm extracted selections. OCR alone does not verify a ticket result.
- The model reports probabilities and historical metrics, not guaranteed outcomes. Accumulator probabilities are especially sensitive to dependence between selections.
- No dark-web scraping, stolen data, account access, or bookmaker automation.

## Quality checks
GitHub Actions runs Python compilation and the pytest suite for this development branch and pull requests targeting `discord-only`. The quality suite targets the active Discord bot and its data, analytics, OCR, and persistence layers.

## Railway
Development changes are submitted through a dedicated pull request targeting `discord-only`; production is not changed until the PR is reviewed and merged. The schema history is preserved for safe upgrades; migration `0003_discord_identity.py` renames the old identity column to `discord_id` without deleting existing user records.

## صائد الفرص والذكاء الاصطناعي الاختياري

- `/hunter` `/drawhunter` `/goalshunter` `/topopportunities`: فحص المباريات القادمة وترتيبها حسب «الجودة العامة» (إمكانية السوق × موثوقية البيانات) وليس الشهرة. لا تُرتَّب مباراة بلا بيانات كافية (حد أدنى 8 مباريات للفريق و30 للمنافسة).
- `/agents <رقم>`: ثمانية وكلاء، وكلها دوال إحصائية محلية. الخيار `use_ai` اختياري ويرسل نصاً إحصائياً عاماً فقط (لا صور ولا بيانات مستخدم) إلى أول مزوّد مفعّل.
- مزوّدو الذكاء الاصطناعي (`GEMINI_API_KEY`، `GROQ_API_KEY`، `CEREBRAS_API_KEY`، `OPENROUTER_API_KEY`) اختياريون، مع بديل تلقائي وميزانية يومية `AI_DAILY_REQUEST_BUDGET` وذاكرة مؤقتة. OpenRouter لا يعمل إلا مع نماذج تنتهي بـ `:free`.
- حدود: لا يوجد بعد اختبار رجعي كامل ولا ربط تلقائي لكل التذاكر بالنتائج؛ الإصابات والتشكيلات غير مدمجة في درجات الفرص.
- مزوّدون إضافيون اختياريون: `MISTRAL_API_KEY`، `GITHUB_MODELS_TOKEN`، `SAMBANOVA_API_KEY`، `NVIDIA_API_KEY`، `HUGGINGFACE_API_KEY` (حدود الطبقات المجانية تتغير؛ راجع لوحة كل مزوّد).
- `/backtest`: اختبار رجعي زمني بلا تسرب يقارن Brier بخط الأساس مع نطاقات ثقة؛ ROI غير محسوب لغياب الأسعار التاريخية.
- `/lossreview` يربط اختياراتك المؤكدة بنتائج فعلية (مطابقة أسماء دقيقة فقط) ويعرض الأنماط الضعيفة فقط عند 5+ اختيارات، دون ادعاء سبب الخسارة.


## Custom GPT Action bridge (read-only)

- The authenticated HTTP bridge is disabled unless BRIDGE_API_TOKEN is set in Railway.
- Generate a high-entropy secret (at least 32 characters) locally and store it only as Railway variable BRIDGE_API_TOKEN. Never paste it into Discord, GitHub, or ChatGPT messages.
- Once enabled, the bridge exposes only read-only endpoints: GET /bridge/v1/status, GET /bridge/v1/fixtures?day=today|tomorrow|live, and GET /bridge/v1/opportunities. All require HTTP Bearer authentication.
- The Custom GPT Action schema is in docs/custom-gpt-action.yaml. Replace its server URL with the HTTPS public Railway domain, import it into GPT Actions and configure Authentication = API Key, Bearer.
- This enables an explicitly configured Custom GPT Action to query the bot when invoked. It does not make the current standard ChatGPT conversation spontaneously receive Discord events. The Action is read-only; no arbitrary command execution, betting, wallet access, or secret retrieval.
- Discord users can use /ask to query the configured free-first AI router. Provider quotas and availability vary; no paid provider is added by this change.
- Set DISCORD_ALLOWED_USER_IDS to your own Discord numeric user ID for private commands. The HTTP bridge has its own independent bearer token.


## UEFA Champions League 50+ cards

- `/uclcards` checks tomorrow's UEFA Champions League matches only. It combines only distinct fixtures and allows up to 10 selections per card.
- A selection must have fresh fixture data (24 hours or newer), fresh bookmaker odds (12 hours or newer), at least 16 historical team observations, quality >= 62/100, reliability >= 65/100, and a conservative lower-bound probability that still implies at least +2% expected value at the quoted price.
- The generator uses deterministic ranking/beam search; it does not add weak picks just to reach 50.00. If no card meets all rules, it explains why and returns no coupon.
- Up to three alternative cards may be returned. Combined probability is a conservative product estimate and assumes independence between different matches; real-world dependence and model error can make it inaccurate. 50+ decimal odds are extremely high risk and are not a prediction of success.
- For automatic preparation, set `UCL_CARDS_CHANNEL_ID` to the numeric ID of a Discord text channel. The bot checks every 15 minutes after 18:00 Europe/Amsterdam and posts the following day's card/report once. It checks recent channel history to avoid duplicates after restarts.
- Odds coverage depends on the PinnFeed plan and available soccer competitions. No odds key or insufficient evidence means no 50+ card is created.


## Dual elite rankings

- `/highestprobability [league]` ranks up to 10 distinct fixtures by conservative lower-bound probability, then point estimate, reliability and sample size. It requires data reliability >= 55/100, at least 16 team observations and estimated probability >= 55%. Only the strongest qualifying market per fixture is shown.
- `/bestvalue [league]` ranks up to 10 distinct fixtures with actual fresh bookmaker prices. It requires conservative expected value >= +3%; where a complete no-vig market comparison exists, it also requires a model edge >= +2%. Only the best qualifying selection per fixture is shown.
- The probability list is not a profitability ranking. The value list may be empty when current prices or evidence do not meet the thresholds; it never invents prices or fills the list with weak picks.
- Both commands use the configured free-first data sources and existing model. They do not place bets. No historical ROI is claimed because complete historical odds snapshots are not yet available for every candidate.


## Intelligence phase 1 — Match simulation and team DNA

- `/simulate fixture_id` runs 20,000 reproducible Monte Carlo draws from the existing Poisson/Dixon-Coles score matrix and reports 1X2, BTTS, over 2.5, expected goals, and the most likely exact scores. The underlying score matrix is model-derived; simulation frequencies are not live match observations or guarantees.
- `/teamdna team` summarizes the latest 10 available historical matches, points per game, goals for/against, clean sheets, failed-to-score rate, home/away splits, and the change between the latest five and previous five matches.
- Both commands use only data already stored from configured free-first sources. They do not add API providers, paid services, schema migrations, or automatic betting.
- Team DNA requires at least five historical matches. Missing data is reported instead of being inferred.


## محرك الذكاء الشامل — جمع، تحليل، وفلترة أقوى النتائج

### مصادر البيانات (تُجمع تلقائياً)
| المصدر | ماذا يضيف | المفتاح |
|---|---|---|
| football-data.org | المباريات والحالة المباشرة والنتائج | `FOOTBALL_DATA_API_KEY` |
| football-data.co.uk | نتائج موسمين لـ17+ دوري، أسعار Pinnacle وBet365 ومتوسط/أعلى السوق، **أسعار الإغلاق** | مجاني بلا مفتاح |
| PinnFeed | خط Pinnacle الحاد | `PINNFEED_KEY` |
| The Odds API | عشرات شركات المراهنات لكل مباراة | `ODDS_API_KEY` (اختياري) |
| OddsPapi | أكثر من 300 شركة (bet365، 1xBet، SBOBet، Pinnacle…)، 250 طلب شهرياً مجاناً مع حماية الحصة | `ODDSPAPI_KEY` (اختياري) |
| ClubElo | نموذج تصنيف مستقل واحتمالات المباريات | مجاني بلا مفتاح |
| أخبار RSS | عناوين الإصابات والإيقافات والتشكيلات مع موثوقية المصدر | مجاني بلا مفتاح |

- **هوية موحدة للفرق**: «Man United» و«Manchester United FC» و«Man Utd» فريق واحد عبر كل المصادر (جدول أسماء مستعارة + مطابقة زوجية آمنة بالفريقين والوقت). لا يُدمج فريقان مختلفان مثل Man City وMan United، ولا الفريق الرديف أو النسائي مع الأول.
- **دمج المصادر المكررة**: المباراة نفسها من مصدرين تُحلل مرة واحدة، وتُجمع أسعارها، ولا تُحسب نتيجتها مرتين في النموذج.

### محرك السوق
- إزالة الهامش بطريقة **Shin** (تصحح تحيز المرشح/المستبعد)، وإجماع موزون يعطي Pinnacle والبورصات وزناً أكبر، وخط حاد منفصل.
- أفضل سعر قابل للشراء لكل اختيار (أعمدة «أعلى/متوسط السوق» معلوماتية فقط ولا تُعرض كسعر).
- تشتت الشركات، المراجحة النظرية، حركة الأسعار (🔥 دخول مال / 🧊 ابتعاد) مع وزن أكبر للشركات الحادة.

### محرك الدمج `/strongest`
- يدمج أربع عائلات مستقلة: **السوق، نموذج الأهداف، الشكل والإحصاءات، Elo** في فضاء اللوغاريتم-الاحتمالي. الأوزان مقيسة على بيانات حقيقية: السوق ≈ 85% من الوزن حين يتوفر، والنماذج إشارة مساعدة (انظر «التقييم على بيانات حقيقية» أدناه).
- عدم اليقين يزيد مع تعارض المصادر وصغر العينة وقِدم البيانات؛ الاحتمال التحفظي = المدمج − عدم اليقين.
- **قوة الإشارة = جودة الأدلة × الأفضلية**: الاتفاق وحده لا يكفي، والاختيارات شبه المؤكدة (> 90%) تُستبعد لأنها بلا قيمة عملية.
- الفلاتر الصارمة: مصدران مستقلان على الأقل أحدهما إحصائي، فارق المصادر ≤ 12 نقطة، EV تحفظي موجب عند وجود سعر. اختيار واحد لكل مباراة، و**لا حشو** عند غياب الأدلة.
- الأوضاع: ⚖️ متوازن · 💎 قيمة · 🎯 احتمال. المستويات: 💎 نخبة (80+) · 🥇 قوي (65+) · 🥈 مراقبة (50+).

### المستخرج الذكي `/webextract` (للمشرفين)
- «فك التشفير» هنا يعني **فك ترميز** البيانات التي ترسلها الصفحة العامة لكل متصفح: JSON-LD، بيانات Next.js/Nuxt، حالات `window.__INITIAL_STATE__`، نصوص `JSON.parse('\x5B...')` المرمزة بالهيكس، حمولات base64 وgzip، الجداول، وترميزات الصفحات العربية (Windows-1256).
- يتحقق من المباريات المكتشفة مقابل قاعدة البيانات، ويعطي بصمة للمحتوى ودرجة موثوقية للمصدر، ويرفق ملف JSON بكل البيانات المفكوكة.
- **لا يتجاوز** تسجيل الدخول أو الاشتراكات أو CAPTCHA أو Cloudflare أو التشفير الحقيقي، ويحترم robots.txt، ويمنع الوصول للشبكات الداخلية (حماية SSRF في كل تحويل). هذا يحمي الخدمة قانونياً ويجعل البيانات موثوقة.

### الاختبار الرجعي بالعائد
- `/backtest` يستخدم الآن أسعار **الإغلاق** الحقيقية (أصعب معيار) لمحاكاة رهانات قيمة بوحدة ثابتة ويعرض ROI ونسبة الفوز بنطاق ثقة.
- النتيجة تُعتبر معروفة بعد ساعتين ونصف من البداية (بدلاً من وقت استيرادها) فلا تُستبعد البيانات التاريخية المستوردة ولا يحدث تسرب.

### تنبيهات تلقائية
- عند ضبط `ALERTS_CHANNEL_ID` تُنشر الاختيارات الجديدة من مستوى 💎 نخبة مرة واحدة لكل اختيار، مع منع التكرار بعد إعادة التشغيل.

> كل ما سبق احتمالات مبنية على بيانات عامة وليس ضماناً. البوت لا ينفذ رهانات ولا يطلب بيانات حسابات المراهنة.


## سجل الأداء المُدقَّق `/record`

- كل اختيار ينشره البوت (من `/strongest`، أو تنبيهات النخبة، أو المزامنة التلقائية كل 6 ساعات لوضعي «متوازن» و«قيمة») يُحفظ **لحظة نشره بسعره** ولا يُعدَّل بعد ذلك، مرة واحدة لكل مباراة واختيار.
- بعد انتهاء المباراة يُحسم تلقائياً من النتيجة النهائية: فوز/خسارة، والربح بوحدة رهان ثابتة، ونسبة الفوز مع نطاق ثقة.
- **CLV (التفوق على سعر الإغلاق):** يقارن السعر المنشور باحتمال Pinnacle العادل عند الإغلاق (أسعار الإغلاق الحقيقية من football-data.co.uk عند توفرها، وإلا آخر خط حاد قبل البداية). CLV الموجب باستمرار هو أقوى دليل مبكر على أفضلية حقيقية.
- `/record` يعرض الخلاصة حسب المستوى والسوق وآخر الاختيارات، وينبّه عندما تكون العينة أصغر من 30 اختياراً محسوماً. `/strongest` يعرض سطراً مختصراً من السجل. للقراءة الآلية: `GET /bridge/v1/record?days=30`.
- إصلاح: عند ورود السعر نفسه مرتين لنفس الشركة في تحديث واحد كان يُسجَّل «تغير سعر» وهمي في كل مزامنة؛ الآن يُحفظ سعر واحد فقط. وأسعار OddsPapi المخزنة مؤقتاً تحتفظ بوقت جلبها الحقيقي.


## تنبيهات حركة السعر المفاجئة `/steam`

- عندما تنزّل شركة حادة مثل Pinnacle سعر اختيار فجأة، فغالباً وصلها مال أو معلومة (إصابة، تشكيلة) قبل أن تنتشر، والشركات العادية تلحقها بعد دقائق.
- البوت يسحب خط PinnFeed الحاد كل `STEAM_REFRESH_MINUTES` (افتراضي 15 دقيقة)، ويقارن الاحتمال العادل الآن بأدنى مستوى له خلال آخر `STEAM_WINDOW_HOURS` ساعات (افتراضي 6). إذا ارتفع بـ`STEAM_MIN_MOVE` أو أكثر (افتراضي 3 نقاط) وكانت الحركة حديثة (آخر 90 دقيقة) يصدر تنبيه.
- التنبيه يعرض: السعر قبل وبعد ووقتهما، الاحتمال قبل وبعد، و**الشركات التي لم تلحق بعد** (سعرها ما زال أعلى من الخط الجديد) مع القيمة المتوقعة وعمر السعر، وعناوين إصابات/تشكيلات حديثة قد تفسّر الحركة (غير مؤكدة).
- كل اختيار ينبَّه عليه مرة واحدة لكل مستوى (🔥 3 نقاط، 🔥🔥 6، 🔥🔥🔥 9+)، والتنبيهات تُحفظ في قاعدة البيانات (ترحيل 0008) حتى بعد إعادة التشغيل.
- **سجل مدقق:** بعد المباراة يُقيَّم كل تنبيه: هل استمر السعر بالنزول حتى البداية؟ هل فاز الاختيار بقدر ما قال السعر الجديد؟ وكم كان العائد وCLV للسعر المتأخر عند الشركات العادية؟ `/steam` يعرض الحركات الحالية وهذا السجل.
- الإعداد: `STEAM_ALERTS_CHANNEL_ID` (أو `ALERTS_CHANNEL_ID`) لنشر التنبيهات في قناة. بدون قناة تُسجَّل التنبيهات وتظهر في `/steam` فقط. راجع حد الطلبات في خطة PinnFeed قبل تقليل الفاصل الزمني.
- الكشف يعتمد على شركات حادة فقط (Pinnacle/PinnFeed/SBOBet/البورصات)، ويتجاهل الأعمدة المجمّعة وحركات الشركات العادية، ويجمع أسعار اللقطة الواحدة معاً حتى لا تظهر «حركة» وهمية من أسعار نصف محدثة.

> الحركة معلومة وليست ضماناً، والسعر المتأخر قد يتغير في أي لحظة. البوت لا ينفذ رهانات.


## النشر اليومي التلقائي لاختيارات النخبة

- بالإضافة إلى `/daily_elite` اليدوي، صار البوت ينشر اختيارات اليوم **تلقائياً مرة كل يوم** في قناة تختارها.
- الإعداد: `DAILY_ELITE_CHANNEL_ID` (أو يرجع إلى `ALERTS_CHANNEL_ID`؛ وإذا كانا فارغين لا يُنشر شيء)، و`DAILY_ELITE_HOUR` (بتوقيت أمستردام، افتراضي 10)، و`DAILY_ELITE_LIMIT`، و`DAILY_ELITE_MIN_PROBABILITY` (نسبة مئوية؛ 0 = الحد الافتراضي).
- **لا يتكرر النشر في اليوم نفسه** حتى بعد إعادة تشغيل الخدمة: يُفحص سجل القناة بحثاً عن بصمة اليوم قبل النشر.
- **ويوم بلا اختيارات يمرّ بصمت** بدل نشر قائمة محشوة. كل اختيار يُنشر يُحفظ في سجل الأداء ويُحسم تلقائياً، فتظهر دقته في `/record`.


## ذاكرة التعلم `/learning_memory`

- ترفع صورة تذكرة بـ `/upload` (محرك OCR بالعربي والإنجليزي موجود أصلاً)، تراجع ما استُخرج وتؤكّده، ثم تُطابَق كل مباراة بالمباريات المخزنة وتُحسم من **النتيجة الحقيقية**.
- **تحسين المطابقة:** كان الربط يتطلب تطابق اسم حرفياً، فكانت معظم التذاكر تفشل بصمت («Man Utd» لا تساوي «Man United»). صارت تستعمل هوية الفريق الموحّدة ثم التشابه، مع رفض أي حالة غامضة بدل التخمين.
- **الجزء المهم:** لكل رهان محسوم يحسب البوت ما كان **نموذجه سيقوله لحظة انطلاق تلك المباراة** — باستعمال المباريات التي سبقتها فقط (`as_of`)، فلا تتسرب النتيجة إلى الرأي الذي يُفترض أنه سبقها. فيظهر لك: نسبة فوزك **لما وافقك النموذج** مقابل **لما خالفك**، وقائمة الخسائر التي كان النموذج متحفظاً عليها.
- يعرض كذلك نقاط ضعفك المتكررة (سوق، نطاق سعر، منافسة، فردي مقابل تراكمي) بحد أدنى للعينة، ويقول بوضوح كم تذكرة لم تُطابَق أو لا يمكن حسمها.
- الأمر **خاص بك وحدك** (رد لا يراه غيرك)، و**لا تُعدَّل أوزان أي نموذج من صورة** — هذه ذاكرة للقارئ، لا مصدر تدريب.


## ملف الفريق `/team_intelligence`

- ما يفعله `/deep_match` لمباراة، يفعله هذا لفريق: تصنيف Elo ومركزه بين كل الفرق المصنفة، الشكل في آخر 12 مباراة (نقاط، تسجيل، استقبال، شباك نظيفة، عجز عن التسجيل)، آخر النتائج، أرقامه الوصفية (ركنيات، كروت، أهداف كل شوط) مقابل معدل دوريه، الأنماط المثبتة إحصائياً، ومبارياته القادمة مع احتمالات Elo.
- يقبل الاسم القريب («Man Utd» تصل إلى «Man United») عبر هوية الفريق الموحّدة، ويرفض الاسم غير المعروف بدل تخمينه.
- كل قسم اختياري: ما لا توجد له بيانات كافية لا يُعرض أصلاً بدل ملئه بتقدير.
- على البيانات الحقيقية: برشلونة المركز #1 من 680 فريقاً، ومان يونايتد #66 بـ0.92 نقطة للمباراة — أرقام مطابقة للواقع.


## فك شفرة المباراة `/deep_match`

- الأداة التي **تربط كل المحركات ببعضها** في تقرير واحد لمباراة واحدة: نموذج الأهداف وأرجح النتائج، تصنيف Elo، تحليل الشوطين، الركنيات والكروت، الشكل والمواجهات المباشرة، عمق السوق وحركته، حركات السعر المسجلة، الأنماط المثبتة إحصائياً للفريقين، ثم الحكم النهائي من محرك الدمج.
- يفصل بوضوح بين **الحقائق المخزنة** (نتائج، أسعار، إحصاءات) و**تقديرات النماذج** (احتمالات).
- وأهم شيء: يعرض قسماً صريحاً **«غير متوفر — لم يُخمَّن»** يسمّي كل محرك لم تكفه البيانات، بدل أن يحذفه بصمت أو يملأه بتخمين.


## تحليل الشوطين `/halves`

- تُستورد الآن **نتيجة الشوط الأول** مع كل مباراة (ترحيل 0010)، فصار كل شوط يُنمذج وحده.
- لكل شوط: الأهداف المتوقعة لكل فريق، نتيجة الشوط (1X2 داخله)، أكثر/أقل من 0.5 و1.5 و2.5 داخل الشوط، والفريقان يسجلان داخله.
- يُحسب من معدلات الفريقين **في ذلك الشوط تحديداً**، فالفريق الذي يبدأ ببطء ويقوى لاحقاً لا يضيع في متوسط 90 دقيقة. تصحيح ديكسون-كولز مُطفأ هنا لأنه مضبوط لمباراة كاملة لا لشوط.
- يعرض أيضاً **توزيع الأهداف بين الشوطين**. على 9,037 مباراة حقيقية: الشوط الأول 1.22 هدف والثاني 1.53 — مطابق لحقيقة أن الأهداف أكثر في الشوط الثاني.
- `/league_monitor` صار يفحص أنماط الشوطين كذلك: «يسجل في الشوط الثاني»، «يستقبل في الشوط الثاني»، «متقدم عند الاستراحة»، «شوط أول بلا أهداف» — كلها باختبار الدلالة نفسه. على بيانات حقيقية ظهرت نتائج صحيحة: برشلونة يسجل في الشوط الثاني في 86% من مبارياته (معدل الدوري 55%)، وPSV متقدم عند الاستراحة في 66% (33%).

## تغطية 34 دوري

- وُسِّعت المصادر من 19 إلى **34 دوري**: 19 دوري أوروبي بإحصاءات كاملة (ركنيات، كروت، تسديدات، شوط أول)، و15 دوري عالمي إضافي بالنتائج وأسعار الإغلاق (الأرجنتين، البرازيل، اليابان، أمريكا، المكسيك، الصين، النرويج، السويد، الدنمارك، فنلندا، النمسا، سويسرا، بولندا، رومانيا، إيرلندا).
- النتيجة على استيراد حقيقي: **18,471 مباراة** بدل 9,037، و**680 فريقاً مصنفاً** بـElo بدل نحو 340، و101,736 سعر إغلاق.
- هذا يقوّي كل شيء يقرأ النتائج المخزنة: تصنيف Elo، نموذج الأهداف، التصحيح التلقائي، ومراقب الأنماط.


## الأدوات الخمس الجديدة

### 🧠 بانية البطاقات الذكية `/slim_kaart_builder`
- تبني بطاقة تصل لسعر إجمالي مطلوب (20 أو أي رقم) بـ**أعلى احتمال فوز ممكن**، لا بأي اختيارات.
- المسألة محلولة كمسألة حقيبة (knapsack): تعظيم مجموع لوغاريتمات الاحتمال بشرط بلوغ مجموع لوغاريتمات السعر، ببحث شعاعي بمستويات (beam per depth) — اختيار واحد لكل مباراة حتى تبقى الأرجل شبه مستقلة، واحتمال كل رجل مخصوم منه عدم يقينه.
- خمسة أساليب: 🛡️ متحفظ · ⚖️ متوازن · 💎 صائد القيمة · 🚀 أسعار عالية · 👑 نخبة.
- **لا تحشو أبداً:** إذا ما وصلت الاختيارات المؤهلة للسعر المطلوب، تعرض أفضل بطاقة صادقة وتقول بوضوح إنها لم تبلغ الهدف.
- تعرض احتمال فوز البطاقة كاملة بصيغة «1 من كل N» — لأن سعر 20× يعني رياضياً فرصة صغيرة مهما كانت جودة الاختيارات.

### 🏆 اختيارات النخبة اليومية `/daily_elite`
- تفحص كل الدوريات وترتّب أقوى الفرص، مع فلتر احتمال اختياري (مثلاً 85%).
- **85% حدّ احتمال معاير، وليس نسبة فوز مضمونة:** اختيار باحتمال 85% يُتوقع أن يخسر نحو مرة من كل سبع. وإذا اجتاز ثلاثة فقط، تعرض ثلاثة — ولا تختلق عشرة.
- كل اختيار يُحفظ في سجل الأداء ويُحسم تلقائياً، فتظهر دقته الحقيقية في `/record` وصفحة الأداء.

### 🔢 النتائج الدقيقة `/correct_score`
- أرجح 10 نتائج باحتمال كل واحدة من مصفوفة ديكسون-كولز، مع محاكاة حتى مليون تكرار ببذرة ثابتة (نتائج قابلة للتكرار)، ومقارنة المحاكاة بالنموذج ككشف اتساق.
- المحاكاة لا تضيف معلومة جديدة؛ هي فحص للنموذج. وحتى أرجح نتيجة تبقى غالباً تحت 15%.

### 🏷️ أسعار Unibet `/unibet`
- أسعار Unibet تصل أصلاً عبر The Odds API (البوت يخزّن كل شركة ترجع)، فلا حاجة لأي تجاوز.
- يعرض سعر Unibet مقابل الخط العادل والإجماع وأفضل سعر متاح، مع القيمة لكل اختيار.
- إذا لم يوجد سعر Unibet للمباراة يقول **UNIBET DATA UNAVAILABLE** — ولا يعرض سعر شركة أخرى على أنه سعر Unibet.

### 🌍 مراقبة الدوريات `/league_monitor`
- يفحص كل فريق في كل دوري بحثاً عن ميول حقيقية: كثرة التعادل، الفريقان يسجلان، أكثر/أقل من 2.5، الشباك النظيفة، العجز عن التسجيل، والنتيجة المتكررة.
- **كل نمط يمر باختبار ذي الحدين الدقيق** مقابل معدل دوريه نفسه، ويحتاج 12 مباراة على الأقل، واحتمال صدفة ≤ 1%، وفارقاً ملموساً (1.25× على الأقل). الصدفة لا تمرّ كنمط.
- على 9,037 مباراة حقيقية أخرج نتائج صحيحة ومعروفة: بايرن 91% فوق 2.5 هدف (معدل الدوري 65%)، بورتو 60% شباك نظيفة (29%)، مان سيتي كرر 3-0 في 20% من مبارياته (4%).
- يبقى نمطاً صمد في الماضي، وليس وعداً بالمباراة القادمة — وفحص فرق كثيرة يُظهر بعض الصدف حتماً، لذلك الحد صارم والعينة معروضة دائماً.


## إحصاءات الركنيات والكروت `/corners`

- تُجمع الآن **الركنيات والكروت والأخطاء** مع كل نتيجة من football-data.co.uk وتُخزَّن في قاعدة البيانات (ترحيل 0009).
- `/corners fixture_id` يعرض لكل مباراة: كم ركنية ينتزع كل فريق وكم يمنح، المدى المتوقع للإجمالي، واحتمالات أكثر/أقل لخطوط شائعة (8.5–11.5 ركنية، 2.5–5.5 كرت). ويظهر سطر مختصر في `/matchreport`.
- **صريح:** اختُبر نموذج الركنيات على 10,513 مباراة حقيقية فكان بالكاد يتفوق على معدل الدوري (Brier ~0.238). لذلك هذه الأرقام **وصفية** لإغناء التحليل وفهم شكل الفريق، وليست أفضلية على سوق الرهان. احتمالات الأكثر/الأقل من توزيع بواسون على الإجمالي المتوقع، كمرجع للسياق فقط.
- وُسِّعت الدوريات من 17 إلى 19 (أُضيفت E3 وSC1)، فزادت النتائج المخزنة من ~8,000 إلى ~9,000 مباراة، وهذا يقوّي تصنيف Elo ونموذج الأهداف والمعايرة أيضاً.


## صفحة الأداء على الويب `/performance`

- صفحة واحدة بالعربي تتحدث كل 10 دقائق: سجل الاختيارات (نسبة الفوز، الربح، ROI، CLV)، **منحنى الربح التراكمي**، التفصيل حسب السوق والمستوى، آخر الاختيارات، سجل تنبيهات حركة السعر، دقة النموذج مع رسم المعايرة، وحالة مصادر البيانات. فترات: 7 / 30 / 90 يوماً / كل السجل.
- تعمل على خادم الويب نفسه (المنفذ 8080) على نطاق Railway: `https://<النطاق>/performance?key=<PERFORMANCE_PAGE_TOKEN>`، والبيانات نفسها بصيغة JSON على `/performance/data.json`.
- **مغلقة افتراضياً:** تُفعَّل بمفتاح `PERFORMANCE_PAGE_TOKEN` (16 حرفاً أو أكثر، منفصل عن مفتاح الجسر) أو `PERFORMANCE_PAGE_PUBLIC=true` لصفحة عامة. للقراءة فقط، بلا سكربتات أو خطوط خارجية، مع `noindex` و`no-store` وسياسة أمان صارمة، وكل الأسماء القادمة من المصادر تُعرض بعد تعقيمها.
- `/dashboard` في ديسكورد (للمشرفين) يرسل لك الرابط مع المفتاح برسالة لا يراها غيرك.
- الرسوم تعمل بالفأرة ولوحة المفاتيح، وتحتها جداول بالأرقام نفسها، وتدعم الوضع الداكن والجوال.
- تعرض الصفحة أيضاً **الأنماط المثبتة إحصائياً** (مع احتمال الصدفة وحجم العينة) و**تغطية البيانات**: كم مباراة ودوري وفريق مخزن، وكم منها بإحصاء الركنيات ونتيجة الشوط الأول، وعدد الأسعار المحفوظة.
- احتمال الصدفة الصغير جداً يُعرض كـ«< 0.0001» لا كـ«0.0000»، لأن القيمة الاحتمالية لا تساوي صفراً أبداً.


## أسعار كانت تُرمى لأن المباراة لم تُخزَّن بعد

التشخيص الجديد كشف السبب فوراً من لوغ الإنتاج. المصادر تُسعّر مباريات حتى أسبوعين مقدماً، لكن البوت كان يخزّن المباريات **ثلاثة أيام فقط** مقدماً، فكل سعر لمباراة أبعد من ذلك كان يُرمى لأن مباراته غير موجودة أصلاً:

```
The Odds API: Tottenham × Fulham (03/12) | Chelsea × Liverpool (05/12) | Aston Villa × Crystal Palace (05/12)
OddsPapi:     Nottingham Forest × Brighton (05/12) | Lecce × Sassuolo (12/12) | Lyon × Marseille (13/12)
```

هذه مباريات دوريات كبرى مغطاة بالكامل، وكانت أسعارها تضيع بصمت.

**وهنا درس:** أول تفسير خطر لي كان ضيق النافذة، فوسّعتها إلى 10 أيام — لكن القياس بعد النشر أظهر أن الأرقام لم تتحرك إطلاقاً (105 → 105). بل إن التوسيع **كسر المزامنة**: نافذة `اليوم−1` إلى `اليوم+10` تساوي 11 يوماً، وواجهة football-data.org ترفض أي مدة تتجاوز 10 أيام بخطأ 400، فتعطّل جلب المباريات كلياً. السبب الحقيقي لم يكن الأسماء (المطابق يحلّها كلها بشكل سليم) بل **أن المباريات لم تُخزَّن أصلاً**. صار المصدر يقسّم أي مدى طويل إلى نوافذ يقبلها، فلا يستطيع أي إعداد أن يعطّله مرة أخرى. صارت نافذة تخزين المباريات **10 أيام** (`FIXTURE_WINDOW_DAYS`) ومطابقة الأسعار تستعمل المدى نفسه. والتوسيع **لا يكلّف أي طلب إضافي**: الطلب الواحد يحمل نطاق التاريخ كاملاً.

وهذا يصبّ مباشرة في الأثر البنيوي الوحيد المؤكد: أسعار أكثر تعني **أفضل سعر** أفضل.

## أداء: تخزين الأسعار كان يُجمّد البوت

بعد توسيع النافذة صار عدد الأسعار أضعافاً، فظهر في لوغ الإنتاج:

```
WARNING discord.gateway: Shard ID None heartbeat blocked for more than 20 seconds.
  ... football_hunter/service.py, in add_odds -> select(OddsHistory)
```

السبب أن `add_odds` كان يسأل قاعدة البيانات عن السعر السابق **لكل سعر على حدة**، آلاف الاستعلامات داخل حلقة الأحداث. صار يُجلب آخر سعر لكل (مباراة، سوق، اختيار، شركة) **دفعة واحدة** قبل الحلقة، مع تحديث الذاكرة أثناء الحفظ حتى تبقى صحيحة.

القياس على PostgreSQL، 2,880 سعراً في الحالة الواقعية (معظم الأسعار لم تتغيّر): **1.44 ثانية → 0.02 ثانية**، أي أسرع نحو 70 مرة. والاختبار يَعدّ الاستعلامات فعلياً، فيفشل لو عاد السلوك القديم.

## تشخيص الأسعار الضائعة

- في كل مزامنة كانت مئات أحداث الأسعار تُرمى لأن أسماء فرقها لم تُطابَق، **دون أن يعرف أحد أيها**. والسعر الضائع مهم: القياس على بيانات حقيقية أظهر أن الفرق بين أخذ **أفضل سعر** وأخذ **السعر المتوسط** يساوي نحو 12 نقطة مئوية من العائد — وهو الأثر البنيوي الوحيد المؤكد في كل ما قِسته.
- صار البوت يحتفظ بعيّنة من أسماء ما لم يُطابَق (حتى 12 لكل مزامنة) ويعرضها في `/debugdata` ويسجّلها في اللوغ. هكذا يتضح الفرق بين **بطولة خارج التغطية** (طبيعي) و**فريق نكتب اسمه بشكل مختلف** (قابل للإصلاح بإضافة اسم بديل).


## إصلاح جوهري: من أين تأتي «القيمة»؟

اختبرت قرار القيمة نفسه على بيانات حقيقية، باستعمال **ما هو معروف فقط لحظة الرهان** (القسم 5 في `scripts/evaluate_models.py`): السعر = أفضل سعر مبكر بين الشركات، والخط العادل = إجماع السوق المبكر بعد نزع الهامش.

| طريقة اختيار الرهان | الاحتمال المدّعى | الواقع | العائد | ثقة 95% |
|---|---|---|---|---|
| تقديرنا المدمج (ما كان يعمل) | 24.1% | 21.2% | **−17.4%** | [−29.9%, **−4.8%**] |
| الخط العادل للسوق (الآن) | 28.7% | **28.5%** | −0.9% | [−23.5%, +21.7%] |

**النتيجة:** الاختيار بناءً على اختلاف تقديرنا عن السوق كان **خاسراً بدلالة إحصائية** — مجال الثقة لا يشمل الصفر. وكلما زعم المحرك «قيمة» أكبر، كانت النتيجة أسوأ. السبب أن ذلك الاختلاف ضجيج لا معلومة.

**ما تغيّر:** صارت القيمة المتوقعة (EV) تُحسب مقابل **الخط العادل للسوق** عند توفره، لا مقابل تقديرنا المدمج.

**وخصم عدم اليقين تبعه:** الخصم كان مصمّماً لتقديرنا نحن. تطبيقه كما هو على خط السوق كان سيقتل كل شيء: عند خصم 0.05 نجا **15 اختيار من 29,448**، مقابل 676 عند 0.01. والسبب أن **خط السوق معاير لحد 0.69%** في كل نطاقات الاحتمال، فخصم 5% ليس حذراً بل فيتو. صار الخصم بحجم خطأ ما يُقاس عليه فعلاً، مع هامش أوسع للسوق الضحل أو السعر القديم. والتقدير المدمج ما زال يُعرض لأنه معاير جيداً، لكنه لم يعد يصنع «قيمة» من تلقاء نفسه. وتجاوُز تقديرنا للسوق تحوّل من **سبب للرهان** إلى **تحذير**، لأن هذا بالضبط ما كان يخسر.

### تجارب أخرى لم تُعتمد (نتائج سلبية صادقة)
- **ضبط rho من البيانات** بدل القيمة الثابتة ‎−0.05: أسوأ على الاختبار (1.0024 مقابل 1.0020)، وبالدوري الواحد أسوأ أيضاً. لم يُعتمد.
- **تعديل أوزان النموذج وElo**: الكسب 0.0002 فقط — ضجيج. لم يُعتمد.
- **معايرة الاحتمال المدمج**: ساءت خارج العينة (0.9853 مقابل 0.9846) لأنه معاير أصلاً. لم تُعتمد.
- **طرق نزع الهامش**: شين هو الأفضل فعلاً، ويتفوق على النسبي بـ0.0016 في الأسواق عالية الهامش. تأكيد للخيار القائم.
- **أي مرجع سوق أدق؟** Pinnacle ليس أفضل من متوسط السوق (تعادل)؛ بورصة Betfair وحدها تتفوق قليلاً. والخلطة الفائزة هي نفس شكل ما يفعله المحرك.


## التقييم على بيانات حقيقية (`scripts/evaluate_models.py`)

اختبار «للأمام فقط» على 20,232 مباراة حقيقية من 17 دوري (football-data.co.uk، المواسم 2023-24 حتى الحالي). كل توقع يُصنع من المباريات التي سبقته فقط. الإعدادات ضُبطت على موسم 2024-25 وحده، والاختبار على 7,503 مباراة بعده. أقل = أدق:

| المصدر (1X2) | Log loss | Brier |
|---|---|---|
| متوسطات الدوري | 1.0756 | 0.6508 |
| نموذج الأهداف السابق (أهداف فقط، كل المباريات بنفس الوزن) | 1.0134 | 0.6066 |
| **نموذج الأهداف الحالي (وزن زمني + تسديدات على المرمى)** | **1.0076** | **0.6026** |
| Elo الداخلي | 1.0095 | 0.6040 |
| سعر السوق المبكر | 0.9899 | 0.5909 |
| سعر الإغلاق | 0.9866 | 0.5887 |

أكثر/أقل من 2.5 هدف (النصف الأحدث من فترة الاختبار): النموذج السابق 0.6879 ← الحالي 0.6803 ← **مع التصحيح التلقائي 0.6789** · سعر الإغلاق 0.6683. وفي 1X2 يحسّن التصحيح الخطأ من 1.0019 إلى 0.9991.

### نموذج الأهداف الجديد
- **وزن زمني:** مباراة عمرها سنة تحسب نحو ثلث مباراة اليوم (معامل 0.003 يومياً)، فالشكل الحالي يظهر بسرعة.
- **التسديدات على المرمى:** الأهداف فيها حظ كثير؛ النموذج يمزج 40% أهداف + 60% تسديدات على المرمى محوّلة بمعدل التسجيل في الدوري. تُستورد مع النتائج من football-data.co.uk وتُحفظ في قاعدة البيانات (ترحيل 0007).
- **قوة الخصم محسوبة:** الفوز على فريق قوي يرفع التصنيف أكثر من الفوز على فريق ضعيف (تقدير الاحتمال الأعظم بدلاً من المتوسطات الخام).

### التصحيح التلقائي للاحتمالات (`/accuracy`)
- إذا قال النموذج 60% يجب أن يفوز الاختيار نحو 60% من المرات. البوت يعيد توقع المباريات الماضية (كل توقع من المباريات التي سبقته فقط)، ويتعلم منها تصحيحاً لكل سوق، ثم يطبّقه على المباريات القادمة فقط.
- على بيانات حقيقية كان النموذج متطرفاً جداً في أسواق الأهداف (يقول 70% والواقع أقرب إلى 65%) وخجولاً قليلاً مع المرشح الواضح في 1X2؛ التصحيح يعالج الاثنين.
- **لا تصحيح بلا دليل:** يُفعَّل التصحيح لكل سوق فقط إذا قلّل الخطأ على مباريات اختبار لم يتعلم منها، وإلا تبقى الاحتمالات كما هي. على بيانات بحجم السيرفر (8,040 مباراة، موسمان) تفعّل لأسواق الأهداف (أكثر/أقل 0.5 و1.5 و2.5 والفريقان يسجلان) وبقي متوقفاً في 1X2 وأكثر/أقل 3.5.
- `/accuracy` يعرض الخطأ قبل التصحيح وبعده ومقارنة بسعر الإغلاق، وجدول «عندما يقول النموذج X% كم يحدث فعلاً». يُعاد الحساب تلقائياً عند وصول نتائج جديدة.

ما تعنيه النتائج بصراحة:
- النموذج الجديد أدق بوضوح من السابق وصار أدق من Elo، لكن **سعر السوق ما زال الأدق**، ودمج النماذج معه لا يحسّن الدقة؛ لذلك يبقى السوق ≈ 85% من وزن محرك الدمج.
- عندما تختلف النماذج مع السعر المبكر، يتحرك سعر الإغلاق نحوها في نحو 50% من الحالات (رمية عملة)، والمراهنة على هذا الاختلاف بمتوسط الأسعار خسرت. لذلك لا تأتي «القيمة» من خلاف النماذج مع السوق.
- مقارنة أفضل سعر متاح بسعر Pinnacle العادل أعطت عائداً قريباً من الصفر بهامش خطأ أوسع من النتيجة؛ لا توجد أفضلية سهلة مثبتة في البيانات العامة. سجل الأداء (`/record`) وقياس CLV هما الحكم الحقيقي مع الوقت.
- ملفات football-data.co.uk توقفت عن نشر أسعار Pinnacle منذ منتصف 2025-26؛ لذلك يقيس سجل الأداء CLV مقابل آخر خط Pinnacle مخزَّن قبل البداية (PinnFeed) قبل متوسطات الإغلاق.
