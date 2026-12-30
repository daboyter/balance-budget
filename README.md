# Balance

A budget that runs on paydays instead of months. You give each paycheck a plan, bring in the downloads from your bank, and Balance tells you what's really left before the next one. It's a small web app that runs on your own computer, and your data stays in one file that belongs to you. No subscription, no account to create, and it never asks for your bank login.

![The current pay period: what's left, what's safe to spend, the funds, and each section against its plan](docs/screenshots/period.jpg)

I built this because our budget lived in a giant spreadsheet, and every import was a chance to break it. The bank already knows what happened, so Balance takes the files the bank gives you and does the bookkeeping: sorting charges into categories, spotting duplicates, matching pending charges once they post, and checking that its total agrees with the bank's to the penny.

_Important Note: This is a personal project shared as-is. I'm not taking issues or pull requests and I can't help with setup, but you're more than welcome to fork it and make it your own. It was written with [Claude Code](https://claude.com/claude-code), and the comments explain the why along with the what, so your own AI tools should find their way around it._

## Try the sample budget

There's a made-up family in here with two years of made-up money, so you can poke at everything without using your own.

1. Install [Python](https://www.python.org/downloads/) 3.9 or newer, if you don't have it.
2. Download this repo (the green **Code** button, then **Download ZIP**) and unzip it.
3. Open a terminal in the folder and run:

```bash
python3 start.py demo
```

On Windows it's `py start.py demo`. The first start takes a minute to set itself up, then your browser opens. Sign in as `demo` with the password `sample-budget`. [The walkthrough](demo/README.md) takes about ten minutes and covers the good parts, with bank files for you to import.

You can also double-click `Start Balance.command` (Mac) or `Start Balance.bat` (Windows). Your computer will probably complain that it came from the internet, because it did.

## Make it work for your family

The easy way is to open this folder in Claude Code, Codex, Cursor or whatever you use, and say:

> Make this work for our family.

[`AGENTS.md`](AGENTS.md) tells it what to ask you, which settings to change, and what not to touch.

To do it by hand, run `python3 start.py mine`. It asks when you get paid, what was in checking, and what name and password you want, and it can start you off with a set of common budget lines. After that:

1. Look over the lines and add your own (**More**, then **Budget lines**).
2. Give each one a plan for this pay period (**More**, then **Plans**).
3. Download a QFX file from your bank and bring it in (**More**, then **Upload**). It might be called Quicken or Web Connect on the bank's site.
4. Sort whatever it didn't recognize in **Review**. Tick "remember" and it'll know next time.
5. Want to see charges before they post? Copy the pending list off your bank's website and paste it in on **Upload**. The first time, Balance may ask what each part is.
6. Bought groceries and a lamp on one receipt? Open the charge and **Split** it between categories.

If you use a credit card, its payment from checking has to be recognized or that money counts twice. [`app/family.toml`](app/family.toml) has the wording it looks for, plus every other setting. Put your changes in your own copy at `~/.local/share/balance-budget/family.toml`. More cards go there too, and the file shows how.

### Bringing in old history

You don't need any history to start, but it's nice to have: **Trends** gets something to show, and **Outlook** can compare with last year. You can do it any time.

1. Download as far back as your bank allows. That's different at every bank. Several smaller files are fine, and overlaps get skipped.
2. Get the same stretch for your credit cards, so the payments pair up with the purchases.
3. Bring them all in on **Upload**, in any order.
4. Sort them in **Review**. Tick "remember" and one answer takes care of that store for good, so two years goes faster than it sounds.

Old pay periods won't have plans, because you didn't make any. Your current numbers don't change either, because Balance still starts counting from the balance you gave it on day one. If you want Amount Left to run through the old periods too, move that starting point back. Give it a date in the first pay period you have all of, and what was in checking going into it:

```bash
cd app
../.venv/bin/python manage.py set-start 2025-01-10 1200.00
```

On Windows that's `..\.venv\Scripts\python manage.py` and the rest is the same.

An AI tool can do most of the sorting for you, and [`AGENTS.md`](AGENTS.md) tells it how. That sends your store names, dates and amounts to the company that runs it. If you'd rather not, Review does the same job without it.

## The words it uses

- **Amount Left** is what checking will have when the pay period ends, once every plan is paid. It's lower than your bank balance on purpose.
- **Safe to Spend** is the lowest Amount Left over the next few paychecks. If the mortgage is coming out of the next one, this is the number that knows it.
- **Funds** are envelopes that keep what they don't spend, like Christmas or car repairs.
- **Rollovers** send an envelope's leftovers to a fund when the period ends. Spend less on gas and the car repair fund grows.
- **Bank Check** compares Balance's records with the bank's balance and complains when they're apart.

There's a small (i) next to most things in the app that explains the rest.

![The Outlook page: two years of history, and where the current plans lead](docs/screenshots/outlook.jpg)

## Your data and your privacy

- Your budget is one file, `~/.local/share/balance-budget/balance.db`, outside this folder. Updating or deleting the code doesn't touch it.
- Balance makes no internet connections. The one exception is `start.py` downloading two or three Python packages the first time.
- Bank files are read and thrown away. The account number in them is never stored.
- It only answers on the computer it's running on. If you want it on your phones too, read [`docs/server.md`](docs/server.md) first, and please don't put it on the open internet.
- The file isn't encrypted, so turn on FileVault or BitLocker, and don't leave bank downloads lying around.
- A backup is made each time you start it, in the `backups` folder beside the budget. Those are on the same disk, so copy them somewhere else now and then.
- If you point an AI tool at your real budget, whatever it reads goes to the company that runs it. The app itself has no AI in it.

## Known issues that I may or may not fix

1. You can't change the pay schedule once there's data in it.
    - Weekly, every two weeks, twice a month and monthly all work, but pick the right one at the start. It knows about weekends, not bank holidays.
2. It knows about one checking account, and as many credit cards as you like.
    - With more than one card, you say which one each file came from. Savings and second checking accounts aren't tracked.
3. The pending list paste depends on how your bank's website copies out.
    - If Balance doesn't recognize yours, it asks you what the parts of one charge are, shows you how the whole list reads, and remembers. If your bank's page copies out as a jumble that won't work, and QFX files are the part to rely on.
4. It's dollars and US dates only.
5. I run it on a Mac and a Linux server. GitHub runs the tests on Windows and starts the sample budget there, but I haven't used it on a real Windows computer.

## License

[MIT](LICENSE). No warranty, as the license says. It's a budgeting tool and not financial advice.
