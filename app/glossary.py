"""
glossary.py: the short explanations behind the (i) buttons on the working
pages (Period, Funds, Review, Upload, a transaction).

Balance has grown its own words (Amount Left, Safe to Spend, funds,
rollovers, the bank check...). Each one gets a few plain sentences here, and
templates/_info.html shows them in a popup next to the label:

    {% from "_info.html" import info %}
    <dt>Amount Left {{ info('amount_left') }}</dt>

One place for all of them, so the app and the repo say the same thing. When a
rule changes in budget.py or elsewhere, change its explanation here too. Keep
each to what a person needs at the moment they tap: what the number is, and
what moves it. The code's own headers have the details.
"""

GLOSSARY = {
    # ── Period page: the overview card ──────────────────────────────────────
    "amount_left": (
        "Amount Left",
        "What checking will have when this pay period ends, once every plan is paid. "
        "It counts plans that haven't happened yet, money set aside in funds, and credit card "
        "purchases, so it's lower than the bank balance on purpose. This is the number to steer by."),
    "checking_bank": (
        "Checking (bank)",
        "The balance the bank reported in the latest download or pending list, with its date. "
        "Real money in the account right now; Amount Left is what's left of it after plans and funds."),
    "safe_to_spend": (
        "Safe to Spend",
        "The lowest Amount Left from this period through the next few. A later period that "
        "spends more than it brings in is paid for out of this one, so this is what's really free. "
        "Spend more than this and that low point goes below zero. The dates are the period at the low point."),
    "in_funds": (
        "In Funds",
        "Money set aside in funds (Christmas, Vacation, spending money...). It's still in "
        "checking but isn't part of Amount Left: it's spoken for until you move it."),
    "pace_funds": (
        "On pace to roll into funds",
        "If spending keeps its pace, what the envelopes with a rollover "
        "rule would leave over when the period ends, all of which goes to their funds. Pace = spent "
        "so far stretched to the whole period. Starts on day 3. A tracker, not a budget number."),
    "pace_left": (
        "On pace to go back to Amount Left",
        "If spending keeps its pace, what the other envelopes where spending less is a choice "
        "would leave over, which goes back into Amount Left when the period ends. Recurring charges, groceries, "
        "giving, savings, medical, bulk buys (diapers, pet food) and rare big charges (car repairs, "
        "taxes, school) aren't counted. Pace = spent so far stretched to the whole period."),
    "checking_start": (
        "Checking at Start",
        "The Amount Left the period before ended with. Each period starts where the last one left off."),
    "spent_or_planned": (
        "Spent or Planned",
        "Everything counted against this period: what's been spent, plus what's still planned. "
        "An envelope counts its plan until spending passes it; once the period ends, exactly what was spent. "
        "Funds count what was set aside for them."),
    "income": (
        "Income",
        "Paychecks and other money in. Until a paycheck arrives, its plan counts."),
    "bank_check": (
        "Bank Check",
        "Compares the bank's latest balance with what Balance's own records add up to at the same "
        "moment. Within $5 it matches; from $15 it turns red, which means a charge is missing, doubled, "
        "or the wrong amount. It checks the records, not the budget."),
    # ── Period page: the cards ──────────────────────────────────────────────
    "funds": (
        "Funds",
        "Envelopes that keep what they don't spend instead of handing it back to Amount Left. Each "
        "period's plan is added to the fund; spending comes out of it; gifts and refunds add to it. "
        "Spending past what a fund holds counts against Amount Left, and the fund stops at $0.00. "
        "Move or empty one on the Funds page."),
    "budget_by_section": (
        "Budget by Section",
        "Each section's spending so far against its plans, recurring envelopes included. The bar turns "
        "yellow from 85% and red past 100%. Tap an envelope to see its transactions."),
    "fund_tag": (
        "fund",
        "This envelope is a fund: it shows spending against what the fund holds this period "
        "(what it had plus this period's plan), and what's left stays in it."),
    "recurring": (
        "Recurring",
        "Envelopes for charges that come on their own schedule (mortgage, subscriptions), planned "
        "in the period they usually post. Not posted yet = its plan still counts. Didn't post = the "
        "period ended without it, so nothing counted; worth a look (it may have slipped into the "
        "next period)."),
    "rolled": (
        "Left over",
        "This envelope has a rollover rule: when the period ended, what it didn't spend went to the "
        "funds shown instead of back into Amount Left."),
    "uncategorized": (
        "Uncategorized",
        "Spending no rule recognized yet. It counts right away so Amount Left stays honest; give it "
        "a category in Review."),
    # ── Funds page ──────────────────────────────────────────────────────────
    "move_money": (
        "Move money",
        "Moves happen in the current pay period. Fund to fund changes only those two balances. "
        "Fund to Amount Left gives the money back to spend (Amount Left goes up). Amount Left to a fund "
        "sets more aside. Leave the amount empty to empty the fund. Undo takes a move back."),
    "rollovers": (
        "Leftovers roll into funds",
        "When a pay period ends, whatever these envelopes didn't spend goes to the funds named, "
        "split by the percents. An envelope that went over rolls nothing. A change applies from the "
        "current period on; periods that already ended keep their numbers."),
    # ── Review and Upload ───────────────────────────────────────────────────
    "same_purchase": (
        "Same purchase?",
        "An import found a charge that might be one already here (same amount, close date, a "
        "different name or amount than expected). It isn't counted until you answer, so nothing "
        "is counted twice."),
    "pending_stale": (
        "Pending, never posted",
        "A pending charge from the bank's list that no download has confirmed after 10 days. "
        "Often a charge that was cancelled or settled under another name. It still counts until "
        "you remove it or keep waiting."),
    "review_uncategorized": (
        "Uncategorized",
        "Grouped by merchant. Choose a category for a group; 'remember' makes a rule so that "
        "merchant is sorted automatically next time."),
    "upload_confirmed": (
        "Confirmed",
        "Pending charges or typed entries (Quick Add, an AI assistant) that the bank has now posted. "
        "The existing row is updated rather than a second one added."),
    "upload_already": (
        "Already here",
        "Lines Balance already has (same bank id, or the same pending item). Uploading a file "
        "twice is harmless."),
    "upload_not_counted": (
        "Not counted",
        "Transfers (the credit card payment from checking, paired with the card's credit) and "
        "ignored lines (account-check pennies, money that only passed through)."),
    # ── One transaction ─────────────────────────────────────────────────────
    "txn_status": (
        "Status",
        "posted = the bank has it. pending = seen in the bank's pending list, not posted yet. "
        "manual = typed in (Quick Add or an AI assistant) and waiting for the bank to confirm it. "
        "All three count in the budget."),
}
