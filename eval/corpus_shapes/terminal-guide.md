# The order desk's terminal

The terminal prints job tickets and reports. Everything below is typed in the black window.

## Printing a ticket

Give the job's number. Two copies come out: one goes with the pallet.

```bash
# the ticket of one job
ticket print \
    --job 4471 \
    --copies 2 \
    --printer desk
```

Add `--draft` to see it on the screen only.

## Monthly report

Run this on the last working day, after the final job is closed.

```bash
report month \
    --format pdf \
    --send-to accounts@example.org
if [ $? -ne 0 ]; then
    report retry --wait 15m
fi
```

The report lists every job with its spoiled sheets.

## When the terminal hangs

Close the window and start the service again.

```bash
sudo systemctl restart order-terminal
journalctl -u order-terminal --since "10 min ago"
```

Call support if the log shows the same error twice.

## Keys

| Key | What it does | Needs a supervisor |
|---|---|---|
| F2 | Opens the last job again | no |
| F5 | Reloads the price list | no |
| F8 | Cancels the job on the screen | yes |
| F11 | Gives a discount above 15 percent | yes |
