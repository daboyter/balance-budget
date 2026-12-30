# The sample budget: a ten-minute walkthrough

Meet the Harpers: two adults, two kids and a dog, paid every other Friday. They're invented, and so is every store, bank and dollar in here.

```bash
python3 start.py demo
```

Sign in as `demo`, password `sample-budget`. The budget pretends it's **Tuesday, January 12, 2027**; the bar at the top says so, and its button moves the date along. The files to import are in `demo/files/`. Every start gives you a fresh copy, so you can't break anything. (Add `--keep` to carry on from last time.)

### 1. Look around

You start on the **Period** page. Compare **Amount Left** with **Safe to Spend**: the next pay period has the mortgage in it, so less is free than it looks. The (i) buttons explain each number.

### 2. Bring in the bank's file

**More**, **Upload**, choose `1-checking-jan-12.qfx`. In the result:

- **4 already here**: the file overlaps what was imported before. That's normal, and harmless.
- **1 confirmed**: somebody typed in "Pizza with the cousins" at the table. The bank's version matched it, so it isn't counted twice.
- **2 need a category**: a pottery shop and a skating rink it hasn't seen before.
- **Bank Check: matches**. Balance and the bank agree to the cent.

Now upload `2-card-jan-12.qfx`, the credit card. The card payment in both files is paired up and stops counting, because the purchases on the card already do.

### 3. Answer Review

Open **Review**. Put *Maple Lane Pottery* and *Trailhead Outfitters* wherever you like. For *Northside Skate Club*, pick Activities (under CHILDREN) and tick "Remember", because it comes back later.

### 4. Split a purchase

Open **Transactions** and click *Meadowlark Superstore*, $86.40. Balance filed it all under Grocery, but that receipt had groceries, a lamp and a pair of kids' boots on it. Open **Split between categories** and fill in:

| Category | Amount |
|---|---|
| Grocery | 41.15 |
| Household Goods | 18.00 |
| Clothing | *(leave it blank)* |

Press **Split**. The blank one gets the rest, $27.25, so nobody has to do the math. The page now lists the pieces, and each counts in its own category. **Undo split** puts it back together, and **Change the split** fixes a mistake.

### 5. Skip ahead to January 16

Press the button in the top bar. Then open `3-pending-list-jan-16.txt`, copy all of it, and paste it into the **Pending list** box on Upload. This is what you'd copy off the bank's website to see charges that haven't posted yet.

**Your bank's page looks nothing like that?** `other-bank-list-jan-16.txt` is the same four charges the way another bank might show them. Paste that in too. Balance doesn't recognize it, so it shows you its guess at what each part is, and how the whole list reads. Fix a label if you like, then press **Looks right**. All four come back as **already here**, because they are, and it'll know that layout from now on.

### 6. Skip ahead to January 25

The pay period ended on the 21st, so a new one is on screen. Upload `4-checking-jan-25.qfx`:

- The Copper Kettle posted for $10 more than the pending charge. It's a restaurant, so Balance takes it for the tip and updates it.
- The skating rink was sorted by itself, because you told it to remember.
- **Bank Check is $71.85 apart**, in red. Bright Hardware was pending at $64.20 and posted at $71.85, and that's not a tip, so Balance won't guess. Go to **Review** and answer **Same purchase**. The check matches again.

Upload `5-card-jan-25.qfx` to finish the card.

### 7. See where the leftovers went

Go back one period with the arrow. Gas and Restaurants show what was **left over**: it went into the Car Repairs and Vacation funds when the period ended. **More**, **Funds** has the totals, and you can move money between them.

### 8. The long view

- **Trends**: where the money goes by month, and which lines keep running over.
- **Outlook**: Amount Left through the end of the year, with two what-ifs already filled in (a minivan payment and a bathroom loan). Change the numbers and press Show.

---

To change the story, edit `demo/build.py` and run `demo/build.py --write-files` with the Python in `.venv`.
