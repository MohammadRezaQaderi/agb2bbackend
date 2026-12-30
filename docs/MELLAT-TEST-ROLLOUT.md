# Restricted real-payment test (Mellat)

For `https://testproject1.baazmoon.com`, the two test APIs and `AGB2B_COPY` only. The owner runs every command and makes the payment. **Money is really taken.** Not run on Windows, the bank sandbox or the real bank yet.

Never touched: `AGB2B`, production services, `report-scheduler-*` (stays stopped).

## What the test allows

| Rule | Where it is enforced |
|---|---|
| Only the listed accounts (1 to 3) get a quote, an order or a bank link. Everyone else gets «پرداخت آزمایشی برای این حساب در دسترس نیست.» | backend, from the phone stored for the signed-in account |
| Every order is exactly 1 NAMA for exactly 10,000 toman (100,000 rials) | backend: quote, order and bank request |
| An account may buy again, any number of times, but only after its previous payment is resolved. Each paid order adds 1 NAMA; repeating a click, a request or a bank return adds nothing | backend |
| Orders made at another price are not repriced and can't be paid | backend |
| A payment already started is completed even if the account or the test is removed | bank returns, resume and operator commands don't ask the test rules |

Payment is closed for everyone when any setting below is missing or invalid. On `AGB2B_COPY`, `AG_MELLAT_ENABLED=true` alone opens nothing. Elsewhere, leave the two test settings out: switching the test on there closes purchases, and never lowers a price.

## Settings

In the server's `.env` only. Never put the numbers in Git, chat, a pull request or a screenshot.

| Name | Value |
|---|---|
| `AG_MELLAT_TEST_MODE` | `1` |
| `AG_MELLAT_TEST_PHONES` | 1 to 3 mobile numbers of the test accounts, separated by commas |
| `AG_ENV` | written out, and not `production` |
| `AG_DB_DATABASE` | `AGB2B_COPY` |
| `AG_NAMA_ENABLED` | `1` |
| `AGB2B_MELLAT_CALLBACK_URL` | `https://testproject1.baazmoon.com/ag_api/payment/mellat/callback` |
| `AGB2B_MELLAT_RETURN_URL` | `https://testproject1.baazmoon.com/payment/result` |
| `AG_MELLAT_USERNAME`, `AG_MELLAT_PASSWORD`, `AG_MELLAT_TERMINAL_ID` | from Behpardakht |
| `AG_MELLAT_ENABLED` | `false` until step 6 |

## Before starting

- Both pull requests are merged into `develop`: backend 43 first, then management frontend 19.
- Behpardakht has confirmed that the terminal accepts requests from this server's address and returns to the callback address above.
- The listed accounts exist, are an institute, a school or an independent counselor, and somebody can open the merchant panel.
- Nobody starts a Refresh during the test. It refuses to run while Mellat is on, and would delete the test orders.

**Stop rule:** when a step does not show the expected result, stop there. Nothing can be paid before step 6.

## Rollout

Use a new CMD window.

**1. Record the current state.** Keep the output. No template may be listed by the last command.

```bat
cd /d D:\WebSites\TestProjects\agb2bbackend
set "TARGET=<approved backend develop commit>"
git rev-parse HEAD
git status --short
pm2 list
git fetch origin develop
git log --oneline HEAD..%TARGET%
git diff --name-only HEAD %TARGET% -- report_templates
```

**2. Update the code.** No migration and no new Python package.

```bat
git merge --ff-only %TARGET%
git rev-parse HEAD
```

**3. Add the settings** with Notepad, with `AG_MELLAT_ENABLED=false`. The second command shows no number:

```bat
notepad .env
venv\Scripts\python.exe scripts\mellat_test_status.py
venv\Scripts\python.exe scripts\mellat_payments.py
```

Expected: `settings: OK`, `AG_MELLAT_ENABLED: off`, `connected database: AGB2B_COPY`, every listed account found, `MELLAT_TEST READY`; and no unfinished payment. `CHECK` names the settings to correct.

**4. Restart the two test APIs.**

```bat
pm2 restart ag-test-api-primary-1
pm2 restart ags-test-student-api-primary-1
curl -f http://localhost:5559/ag_api/health
curl -f http://localhost:5560/ags_api/health
findstr /C:"Mellat test mode" logs\ag-test-api-primary-1-error.log
```

Expected: the newest lines say `Mellat test mode: open`. `closed, check …` means that the process has other values than the file: PM2 can keep an old copy of a setting.

**5. Install the management frontend.** `<app>` and `<folder>` are shown by `pm2 list` and `pm2 describe <app>`. Build beside the live site; keep the two feature settings as they are on the site today.

```bat
cd /d <folder>
git status --short
git rev-parse HEAD
git fetch origin develop
git merge --ff-only <approved frontend develop commit>
call npm ci --legacy-peer-deps
set "REACT_APP_GAMES_ENABLED=1"
set "REACT_APP_NAMA_ENABLED=1"
set "REACT_APP_API_BASE_URL=https://testproject1.baazmoon.com"
set "BUILD_PATH=build_mellat"
call npm run build
dir build_mellat\index.html
pm2 stop <app>
ren build build_before_mellat
ren build_mellat build
pm2 start <app>
```

Then, still without any payment: a listed account sees ۱ نما and ۱۰٬۰۰۰ تومان, with «درگاه پرداخت فعال نیست». Another account sees «پرداخت آزمایشی برای این حساب در دسترس نیست.» and no price.

**6. Open the gateway.** Set `AG_MELLAT_ENABLED=true` in `.env`, then:

```bat
cd /d D:\WebSites\TestProjects\agb2bbackend
venv\Scripts\python.exe scripts\mellat_test_status.py
pm2 restart ag-test-api-primary-1
curl -s -o NUL -w "%{http_code} %{redirect_url}" -X POST https://testproject1.baazmoon.com/ag_api/payment/mellat/callback -d "RefId=none&ResCode=17&SaleOrderId=1"
```

Expected: `READY`, then `303` with `…/payment/result?payment_status=invalid_callback`. This proves that the bank's return reaches the API. It is not a payment.

**7. The owner pays.** Check that the bank page shows **100,000 rials** before entering a card; if not, leave the page. Afterwards:

```bat
venv\Scripts\python.exe scripts\mellat_payments.py
```

Expected: the site says «پرداخت تأیید شد و ظرفیت به حساب شما افزوده شد», the account has exactly 1 NAMA more, the merchant panel shows one settled payment of 100,000 rials, and nothing is unfinished. «سوابق پرداخت» does not show it: that page lists only payments of the old system. Only then may the same account buy again; every purchase takes another 10,000 toman. For anything else, don't pay again: follow "Operator review" in `PRICING_PAYMENT_PHASE3_MELLAT.md`.

## Rollback

**A. Stop new payments.** Set `AG_MELLAT_TEST_MODE=0` and **leave `AG_MELLAT_ENABLED=true`**, so that a payment already at the bank is still completed.

```bat
pm2 restart ag-test-api-primary-1
venv\Scripts\python.exe scripts\mellat_payments.py
```

**B. Switch Mellat off** only when that list is empty or every open payment has been resolved: set `AG_MELLAT_ENABLED=false` and restart. While Mellat is off, a payment returning from the bank is not recorded.

**C. Previous frontend.**

```bat
pm2 stop <app>
ren build build_mellat_removed
ren build_before_mellat build
pm2 start <app>
```

**D. Previous backend code.** Only after B: the older code doesn't know the test and would offer normal prices to every account.

```bat
git reset --keep <commit from step 1>
pm2 restart ag-test-api-primary-1
pm2 restart ags-test-student-api-primary-1
```

A payment that was taken is refunded only by the owner in the bank's panel. The backend doesn't refund or take capacity back.

## After the test

Do A, then B, and delete the numbers from `.env`.
