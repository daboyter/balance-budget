# Balance: guide for AI assistants

Balance is a pay-period budget for one household: a Flask app with a SQLite file, run locally with `start.py`. People start at `README.md`. This file is for you, the assistant working on someone's copy.

## "Make this work for our family"

Go in this order. Most households need settings, not code.

1. **Show it first.** Offer `python3 start.py demo` (a made-up family; `demo/README.md` is the walkthrough) if they haven't seen it.
2. **Ask, a few at a time:**
   - How often are they paid (weekly, every two weeks, twice a month, monthly), and when? If it's on set days, what happens on a weekend? Is there a second paycheck?
   - One checking account, and which credit cards?
   - Can their bank download QFX, OFX or "Quicken / Web Connect" files? CSV works but matches less reliably.
   - Which budget lines do they want? Which bills recur, on what day?
   - One computer, or phones as well?
3. **Settings.** Everything household-specific is in `app/family.toml`, with comments. Don't edit that file: theirs is `~/.local/share/balance-budget/family.toml` and needs only what differs. `python3 start.py mine` creates it and asks for a name, password, payday and balance. **Let the person answer those prompts themselves, in their own terminal; never ask for their password.**
   - Set `[pay]` before any data goes in. Transactions and plans are stored by period number, so the schedule can't change later. Two people paid on different schedules: use the one that pays for most of the budget.
   - `[income]` and `[budget] sections` also only seed a new database. Set them before the first run, or use the Budget lines page afterwards.
   - `[card] payment_in_checking` and `payment_on_card` must match their banks' wording, or card spending counts twice. Ask them for the wording of one card payment from each statement. Each further card is an `[[another_card]]` block, and can be added at any time.
4. **Lines, plans, rules** are data, not code. They're edited in the app, or through the API (`app/api.py`) or MCP server (`mcp/server.py`).
5. **First import:** preview with `manage.py import-bank FILE --dry-run`, then the real one. Set `BALANCE_DB` to their database when running `manage.py` by hand, and use `.venv`'s Python. Bank Check should match; if it doesn't, the starting balance or date is the first suspect.
6. **Old history**, if they want it: see the next section.
7. **Code changes** only for what settings can't do. The common ones are below.

## Importing old history

It gives Trends something to show and Outlook a last year to compare with. Old periods have no plans unless someone adds them. It can wait until they're comfortable with the app.

**Ask before you start.** Sorting it with your help sends store names, dates and amounts to the company that runs you. If they'd rather not, they can do all of it on the Upload and Review pages.

How far back they can go depends on the bank. Several smaller files are fine, in any order; overlaps are skipped. Get the same stretch for each credit card, or its payments stay in checking as spending. Don't open the bank files yourself: `manage.py` reads them.

Run these in `app/`, with `../.venv/bin/python`:

```bash
python backup.py
python manage.py import-bank FILE.qfx --dry-run
python manage.py import-bank FILE.qfx
python manage.py uncategorized
python manage.py apply-categories plan.json --dry-run
python manage.py apply-categories plan.json
```

1. Back up, then dry-run and import each file. With several cards, add `--account "Card name"`. Card payments show as unpaired until the card's own file is in.
2. `uncategorized` lists what's left, grouped by store, with the key for each group.
3. Propose a category for each group. Use their existing lines where one fits. Ask about the unclear ones, and about stores that sell everything; don't guess.
4. Write the answers to `plan.json`, somewhere outside this folder. The format is at the top of `app/bulk.py`. `"rule": true` files that store the same way from now on, so leave it off where the answer varies.
5. Dry-run it, show them the result, then apply it. Only uncategorized charges are touched by groups. Delete `plan.json` afterwards.

**Moving the start back is optional.** Balance counts from the starting balance given at setup, and the current numbers are right without changing it. To carry Amount Left through the old periods as well, run `manage.py set-start DATE BALANCE`, with a date in the first period that's completely covered and the checking balance going into it. The card's history has to reach back as far. Bank Check should match before and after; if it only fails after, the balance or the date is wrong.

## Their financial data

- Real budgets, bank files and `family.toml` stay out of this folder and out of git. `.gitignore` is a backstop, not the plan.
- Whatever you read goes to the company that runs you. Tell them before you open a real bank file or database, and prefer the demo or the tests for trying things out.
- QFX files contain the account number. Don't print or copy it anywhere.
- Never edit their database directly. Make a backup (`app/backup.py`) before anything that changes a lot of rows.
- If they fork this publicly, check that nothing of theirs is in the commit.

## Changes that need code

- **A second checking or savings account.** Cards are settings (`[[another_card]]`), but there's one checking account. Amount Left, the carry-forward and Bank Check are all about that one (`budget.py`, `bankcheck.py`), and so is the pending list. Decide with them what a second account should mean before writing anything.
- **A pending list the teaching form can't handle.** `app/pending.py` reads one built-in layout; for any other, the Upload page has the person label one charge and `app/pastelayout.py` finds the rest. Let them try that first: it needs no code, and you never see their data. If it still fails, get a sample with the names and amounts changed and add it to `tests/test_pastelayout.py`.
- **Another currency.** Amounts are integer hundredths; `fmt` and `parse_cents` in `app/money.py` do the display and reading. Some templates write `$` themselves.

## Where things are

| Need | Look at |
|---|---|
| How the app fits together | `app/app.py`, top comment, then each file's own |
| Settings | `app/family.toml` (what), `app/config.py` (how it's read) |
| Tables, and what's stored versus calculated | `app/db.py`, top comment |
| The budget's rules: envelopes, funds, rollovers, Amount Left | `app/budget.py`, top comment |
| Imports and duplicate matching | `app/importer.py`, `app/ledger.py` |
| Pending lists | `app/pending.py` (built in), `app/pastelayout.py` (taught) |
| Every change to data | `app/store.py` |
| Explanations behind the (i) buttons | `app/glossary.py` |
| The sample budget | `demo/build.py`, `app/demomode.py` |

## Rules to keep

- **Money is integer cents** everywhere; turn it into dollars only for display. No floats.
- **Calculated numbers are never stored.** Plans and transactions are; totals and states come from `budget.py` each time.
- **Every change goes through `store.py`**, which records who made it. The functions don't commit; the caller does.
- **Every page needs a sign-in and every form a `csrf_token`.** The API uses a token instead and ignores browser sign-ins. Keep them separate.
- **No outside resources**: no CDNs, web fonts or inline scripts. The security policy in `app.py` blocks them.
- **Use `clock.today()`**, not `date.today()`, so the demo's pretend date works.
- A changed budget rule needs its explanation in `glossary.py` changed too.
- The people using this may not write code. Keep the comments explaining why, and say in plain words what you changed.

## Tests

```bash
.venv/bin/pip install -r app/requirements-dev.txt
cd app && ../.venv/bin/python -m pytest -q
```

They use temporary databases and their own settings, never the person's. After changing pages, also look at them in the demo, at phone width and in dark mode.
