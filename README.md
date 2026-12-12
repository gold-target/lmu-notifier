# LMU Special Events → Discord notifier

Posts Le Mans Ultimate Special Event reminders to a Discord channel:

- **Weekend announcement**: 5 days before each Special Event weekend, with track, length, classes and race start times.
- **Race reminder**: 60 minutes before each race time slot. It pings a role if you set one.
- **News watch** (optional): posts new official LMU articles that mention Special Events, so you know when the calendar or time slots change.

Start times use Discord's timestamp format, so everyone sees them in their own time zone.

It uses only the Python standard library and runs free on GitHub Actions. You don't need a server.

## Why there's a schedule file

Le Mans Ultimate has no public API for Special Events. The official calendar is a news article, and exact time slots are published nearer each event (in game, on racecontrol.gg and on lemansultimate.com). You keep `events.json` up to date and the bot does the rest. The news watch is there to tell you when an update is needed.

## Setup (about 10 minutes)

1. **Create a Discord webhook.** Go to Server Settings → Integrations → Webhooks → New Webhook. Pick the channel and copy the webhook URL. Keep the URL private, because anyone who has it can post to your channel.
2. **Create a GitHub repository** (it can be private) and upload these files, including the `.github/workflows/notify.yml` folder.
3. **Add the webhook as a secret.** In the repo, go to Settings → Secrets and variables → Actions → New repository secret. Name it `DISCORD_WEBHOOK_URL` and paste the URL in.
4. **Test it.** Go to Actions → "LMU Special Events notifier" → Run workflow. From then on it runs every 15 minutes by itself.

To ping a role, turn on Developer Mode in Discord (Settings → Advanced). Then right-click the role, choose Copy Role ID, and paste the ID into `ping_role_id` in `events.json`.

## Keeping the schedule up to date

Edit `events.json` (you can do it in the GitHub web editor, including on mobile). Copy the `_how_to_add_an_event` block into `events` and fill it in:

```json
{
  "id": "2027-01-daytona-24",
  "name": "LMU Special Event",
  "duration": "24 Hours",
  "track": "Daytona",
  "classes": ["Hypercar", "LMGT3"],
  "weekend_start": "2027-01-22",
  "weekend_end": "2027-01-24",
  "slots_utc": ["2027-01-23T14:00:00Z", "2027-01-24T02:00:00Z"],
  "link": "https://lemansultimate.com/..."
}
```

- Write the times in **UTC** with a `Z` on the end. UK time is the same as UTC in winter and an hour ahead of UTC in summer.
- You can leave `slots_utc` empty at first. The announcement will say the times are TBA, and reminders start once you add the times.
- Don't change an event's `id` after it has been announced, or the announcement will be posted again.

## Settings (`config` in events.json)

| Setting | Default | What it does |
|---|---|---|
| `announce_days_before` | 5 | How many days before the weekend to post the announcement |
| `remind_minutes_before` | 60 | Minutes before each race to remind people (0 turns reminders off) |
| `ping_role_id` | empty | Role to @mention on announcements and reminders |
| `news_feed_url` | LMU site feed | RSS feed to watch. Leave it empty to turn the news watch off |
| `news_keywords` | special event, … | An article is posted only if its title or summary contains one of these |

The default news feed address is the standard address for this kind of website, but I haven't been able to confirm that it works. If it fails, the bot logs a warning and the reminders carry on as normal.

## Running it locally instead

```bash
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
python lmu_notifier.py --list      # show upcoming events
python lmu_notifier.py --dry-run   # show what would be posted
python lmu_notifier.py --test      # send a test message
python lmu_notifier.py             # normal run (schedule it every 10–15 min with cron)
```

## Notes

- GitHub's scheduled runs can be 5–15 minutes late at busy times. The 60-minute reminder allows for this, but don't set it below about 20 minutes.
- GitHub pauses scheduled workflows in repos with no activity for 60 days. The bot's own state commits count as activity in most cases. If it ever stops, re-enable it from the Actions tab.
