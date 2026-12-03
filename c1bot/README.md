# C1 farming bot

Run these commands from the L2-Pog workspace in PowerShell with Python 3.11 or later. The desktop dashboard and CLI both attach to the running C1 client.

## Setup

~~~powershell
python -m venv .l2c1\bot-venv
.\.l2c1\bot-venv\Scripts\python.exe -m pip install -r c1bot\requirements.txt
~~~

The bot requires `L2.bin` alongside `Engine.dll`, `NWindow.dll`, and `WinDrv.dll` with the verified hashes. It looks in the workspace's `Legacy\system` folder by default. If the client is installed elsewhere, set `C1BOT_CLIENT_DIRECTORY` to its `system` folder before launching from PowerShell.

~~~powershell
$env:C1BOT_CLIENT_DIRECTORY = 'C:\Path\To\Client\system'
~~~

## Desktop UI

~~~powershell
.\Start-C1-Bot-UI.ps1
~~~

Open the C1 client and log in as far as character selection, then click **Locate character**. When the dashboard says **Enter world**, enter with the character you want to control. Click nearby ground once while the bot is attached to calibrate movement for that client session. The dashboard waits for calibration before starting a farm run.

After calibration, movement continues while another application owns the Windows foreground. The bot keeps C1's internal viewport active without bringing the game window forward; normal Windows keyboard and mouse input still goes to the application you are using.

During farming, the dashboard shows net EXP gained in the current run and the live projected EXP per hour. The run report retains confirmed kill counts for kill limits and diagnostics.

The dashboard watches the native CAPTCHA image callbacks, native dialog boxes, and the generic `SetHtmlDialogMsg` call. Any signal raises a persistent human-check warning and plays three system beeps two seconds apart. Farming finishes the current fight and any eligible recent attackers without selecting another target; route replay stops immediately. The bot then repeatedly requests the client's normal Restart flow until the server accepts it and leaves the character at selection. Review the client before manually re-entering and starting again. Native and HTML dialogs intentionally use the same conservative shutdown behavior.

The **Targets** checklist fills with NPCs discovered by the client and looks up **Level**, **Aggro**, and **Social** in the C1 wiki. A dash means the value is unknown. Check the types you want to farm. Nearby counts refresh while the dashboard is attached. Changes apply to the next engagement. Clearing every checkbox during a run pauses new engagements until you check a type or the run ends.

Use **Start farming** and **Stop** to control the run. **Stop** keeps the dashboard attached so you can start another run in the same session. Click **Detach** while idle or close the dashboard to release the attachment. The game stays logged in. Return to character selection before making a fresh attachment.

Dashboard runs have no time or kill limit. The dashboard shows level, HP, MP, net EXP gained, and the live projected EXP per hour for the current run. Confirmed kills remain available in the run report for limits and diagnostics. The final EXP rate remains visible after farming stops and is included in the JSON produced by **Copy report**. The desktop UI uses Tkinter, which is included in a standard Windows Python installation.

The **Inventory** tab shows live quantities aggregated by item ID. Item names are resolved in the background from the C1 wiki and cached indefinitely in `.l2c1/items.json`; an unresolved item temporarily appears as **Item #ID**.

**Recent attackers** lists mobs whose attacks the client reported against your character, including misses. Red rings mark those mobs in **Local view**. A mob clears from the display after 10 seconds without another attack, or when it dies or disappears. A mob that starts chasing you appears once the client reports its first attack.

When choosing its next target, the bot picks the closest eligible recent attacker in the farm area first, even if you haven’t checked that mob type. With no eligible attacker, it picks from the checked types. Clearing all target checkboxes pauses new fights.

Target-selection retries do not cancel the client’s current target first. If C1 still does not confirm selection after a retry, the bot temporarily backs off that target. When the unselectable target is actively attacking, the bot first makes one boundary- and threat-checked defensive move, waits briefly, and then tries it again. An unselectable target that is not attacking is skipped for 15 seconds while other targets remain available.

After three consecutive complete selection failures, the bot treats the problem as client-wide instead of rotating through more NPCs. It refreshes the native input context and probes self-selection twice. If the client still does not acknowledge actions, farming stops, the dashboard alerts, and the operator must bring Lineage to the foreground before starting again.

**Recenter while idle** is enabled by default. After three seconds without an eligible target, the bot makes one continuous, boundary-checked walk toward a randomized point near the farming run's starting anchor. It immediately interrupts that movement for a target, attacker, recovery, buff, or human-check event. Disable the setting if you want the character to remain exactly where its previous fight ended.

Set **Aggro range** under **Farm settings** to the measured range used for every monster marked aggressive. It defaults to 1,000 game units and overrides the wiki range so it can be tuned for the server. The bot adds a fixed 150-unit anticipation margin when deciding that an aggressive mob is imminent or that its range crosses an approach. Before a distant engagement, it treats every closer aggressive mob as a route hazard, including unchecked types, and prefers another checked target with a clear direct approach. If every useful approach is blocked, it starts toward the preferred target but stops and fights the aggressive blocker when the client's actual route enters that mob's configured range. Once combat starts, it finishes the current fight.

Set **Social radius** and **Social count** under **Farm settings** to avoid large pulls. For example, radius 300 and count 2 skips a new target when at least two other living mobs marked **Social** are within 300 game units of that target, within the configured monster Z tolerance, and share either the first or last word in their names. The name check ignores capitalization, so `Crimson Spider` groups with both `Crimson Ant` and `Plain Spider`. The filter includes unchecked mob types and neighbors outside the farm area. Recent attackers and imminent aggressive mobs remain eligible for self-defense. A count of **0** turns the filter off.

The bot skips or yields a mob if the client reported another player's basic attack, missed attack, or skill cast against it in the last 10 seconds. It can still fight that mob in self-defense if the mob attacked your character in that same window.

Each attachment creates a timestamped folder under `.l2c1/logs/`. `activity.log` saves the **Activity** messages. `events.jsonl` saves the **Logs** events with their full payloads. Both use UTC timestamps and are updated during the session. Stopping and restarting farming on the same attachment continues writing to the same files. The Activity tab shows the folder path when logging starts.

Set **Rest below (% HP)** and **Rest below (% MP)** under **Farm settings**. They default to 55% HP and 40% MP, and the dashboard saves both settings between launches. The bot fights eligible recent attackers before resting. If a mob attacks during recovery, the bot stands up to defend itself when the mob is eligible to fight. Once clear of attackers, it rests if either resource is below its threshold and recovers the low resource to 90%. Set the MP threshold to 0 to disable MP-triggered resting.

**Panic flee** is disabled by default. When enabled, HP strictly below **Panic below (% HP)** latches an emergency state during farming, scripts, route replay, or route calibration. The bot cancels the current operation and target, stands if necessary, ignores the farming boundary, and repeatedly issues 300–500 unit escape legs in the direction that maximizes distance from all recent attackers. A stalled leg causes it to try another heading, and newly observed attackers affect the next leg. With every escape leg it requests the client's normal Restart flow and keeps fleeing if the server rejects or does not answer. Restart removes the character from the active world without closing the client's TCP connection. After an accepted panic restart, the bot waits one second, re-enters the same selected character, refreshes inventory and movement state, and resumes ordinary farming when an active farming profile is available. Low HP triggers recovery before returning to the farming area, and panic re-arms after HP reaches its threshold; a new attacker re-arms it immediately. A death, human check, lost connection, missing character selection, or **Detach** prevents automatic re-entry. Scripts and routes restart as ordinary farming rather than replaying their prior steps.

While attached and idle, open **Combat skills** to see the character’s enabled, learned active skills. Select a skill and click **Use skill**, then arrange the selected skills with **Move up** and **Move down**. The dashboard saves the order by character. The bot checks the reported cooldown and any available MP and range values, and the game applies its normal skill requirements. It uses basic attacks when no selected skill is available or the priority list is empty.

Select a skill row to set **Enemy HP above (%)** or **My MP above (%)**, then click **Save conditions**. The dashboard saves these rules per skill and character. Leave either field blank to skip that check. If both fields are set, both percentages must be strictly above their thresholds. When target HP is unavailable, a skill with an enemy HP condition waits for an HP reading while the bot tries other eligible skills or basic attacks.

When the client reports a skill use by your character, the bot reads the reuse duration in milliseconds and tracks the expiry for that skill ID. This also applies to manual casts observed while attached. When a bot attempt produces no cooldown update, it waits one second after the attempt resolves before retrying that skill.

Use **Buff Skills** to choose and prioritize learned skills to cast on your character during a farm run. The dashboard saves this list and the optional **My MP above (%)** condition separately for each character. Buffs run between fights while standing, after current attacks or casts finish and the recent-attacker list clears. The bot confirms your character is selected before casting and skips effects the client still reports as active. A skill with no observed lasting effect is attempted once between engagements.

For regular bow attacks, the bot gives auto-attack 250 ms after the reported cooldown ends to start the next shot. If no new shot starts, it requests another attack on the current target. An explicit bow cancellation skips the 250 ms grace period and retries as soon as the reported cooldown permits.

Enable **Maintain distance** under **Farm settings** and set **Retreat at (game units)**. The default is 180, and both settings are restored when the dashboard restarts. When the target comes within that distance, the bot tries a short step away or sideways within the farm area, then resumes its normal attack on the same target. It queries the client for the destination's ground Z near the player's floor and uses the pawn's Z when the query finds no ground. If a move fails to make progress, the bot keeps fighting and tries another direction when available.

Retreats check the route against nearby aggressive mobs and social mobs whose names share the target's first or last word. The bot uses the known ranges and checks the waypoints the client reports. When a range is missing, it uses 1,000 game units for aggressive mobs and 300 for social mobs. If a safe retreat is unavailable, it stays engaged and keeps fighting. Movement that increases the distance from a mob can leave a range the character already overlaps.

### Draw an allowed area

1. Choose **Locate character** to update your marker in the current view.
2. Click the map to place corners or choose **Add point at character** to use your current position. When the outline is ready, choose **Close area**. Use **−** and **+** or the mouse wheel to zoom, and right-drag to pan. **Undo** removes the last corner while drawing.
3. Choose **Start farming**. Your character must be inside the outline on the same floor. The bot skips targets and drops that require crossing the outline and stops if it observes the character leaving the area.

Drag a corner to adjust it before or after saving the area. A valid change to a saved area is saved when you release the corner. A change that would make the outline cross itself leaves the corner where it was.

The desktop UI saves one drawn area across runs and restarts. **Clear** removes the outline and restores the **Radius** control. The radius is measured from your character's position when you start farming. The bot skips targets and drops outside the radius and stops when it observes the character outside it. The map shows nearby NPCs and your character's observed position, with a separate **Activity** tab for the log and report.

**World view** switches the background to the detailed Classic radar atlas extracted from the installed client's `SysTextures\L2_RadarMap.utx`. The first launch generates `.l2c1\downloads\c1-radar-map-classic.png` and its coordinate metadata; later launches reuse that cache unless the source package changes. If extraction is unavailable, the illustrated C1 map remains the fallback. **Local view** switches back to the coordinate grid. Both views share the current pan, zoom, markers, and drawing tools.

### Record and replay a path

Choose **Locate character** and wait for **Ready**. Open **Routes**, choose **Record path**, name it, and walk the route in C1. Choose **Stop recording** to save it under `.l2c1/paths/`. The arrow shows the recorded direction in either map view in the **Routes** tab.

To build a route directly on the map, choose **Draw route**, then click to add numbered waypoints or drag a waypoint to move it. Manually drawn routes start without elevation data. Their first replay walks the route in its drawn direction, splits long gaps into movement-sized legs, records the character's live Z at each leg, and saves the calibrated route for normal replay. If calibration stalls, the editor reopens with the failed waypoint selected; move the character to a usable nearby position, choose **Replace with character position**, save, and calibrate again. Editing a manually drawn route marks it for recalibration. Recorded routes are unchanged by this process.

Select the saved path and choose **Replay path**. Check **Reverse** to flip the map arrow and travel toward the original start. Replay selects the closest waypoint within the configured **Monster Z tolerance**. When that waypoint is more than 1,200 units away, it first approaches it along a straight pre-route split into movement-sized legs, then follows the remaining recorded waypoints in the selected direction. If a nearby entry is blocked it can try the next two nearby waypoints. On straight or gentle segments, replay targets the following waypoint up to 75 units early for continuous movement; sharp turns, elevation changes, route entry, and the final destination still require precise arrival. Replay keeps walking during combat. It ends when a leg stalls, the character sits or dies, the client disconnects, or you choose **Stop replay**.

### Automation scripts

The dashboard can run one trusted local Python script alongside farming. Save scripts as `.py` files under `.l2c1\scripts\`, choose one in the **Scripts** tab, and then choose **Start farming**. Choose **Refresh** after adding or renaming a script while the dashboard is open.

Each script must define `async def main(bot)`. This example stops farming after collecting ten of an item, waits two seconds while continuing to observe the client, and then follows a saved route in its recorded direction.

~~~python
ITEM_ID = 57
ROUTE_NAME = "Road to town"


async def main(bot):
    await bot.wait_until(lambda: bot.inventory.count(ITEM_ID) >= 10)
    await bot.stop_farming()
    await bot.wait_seconds(2)
    result = await bot.run_route(ROUTE_NAME)
    bot.log(result)
~~~

The MVP scripting API consists of `bot.inventory.count(item_id)`, `bot.wait_until(condition)`, `bot.stop_farming()`, `bot.wait_seconds(seconds)`, `bot.run_route(name)`, and `bot.log(message)`. Route names are matched without regard to letter case and use the configured **Monster Z tolerance**. A manually drawn route must complete its first calibration from the Routes tab before a script can use it. A missing route or script error stops the automation and appears in Activity.

Scripts are ordinary trusted Python code with access to the same computer account as the bot; only run scripts you wrote or reviewed. The dashboard Stop button cancels both the script and its current farm or route operation. Human-check detection always takes precedence: an automation cannot acknowledge the prompt or start a route while one is pending.

To add the [Lineage 2 Wiki C1 world map](https://lineage2wiki.org/c1/world-map/) to another checkout, run this from the workspace before launching the dashboard.

~~~powershell
New-Item -ItemType Directory -Force .l2c1\downloads | Out-Null
curl.exe --fail --location --output .l2c1/downloads/c1-world-map.jpg 'https://lineage2wiki.org/wp-content/themes/wiki_theme/images/worldmaps/c1.jpg'
~~~

## First CLI run

Open the C1 client to character selection, run `inspect`, then enter the world when prompted.

~~~powershell
.\.l2c1\bot-venv\Scripts\python.exe -m c1bot inspect
~~~

Choose an NPC ID from `nearby_attackable_npc_display_ids` in the output. Return to character selection before starting `farm` and substitute your chosen ID in the example.

~~~powershell
.\.l2c1\bot-venv\Scripts\python.exe -m c1bot farm --target-id 20325 --kills 3 --duration 180
~~~

Repeat `--target-id` to allow multiple NPC types. The default radius is 500 game units from the starting position. Use `--radius` to change it and `--center X Y Z` to fix the farming center across separate runs. Both commands accept `--character` to check the exact character name after entering the world.

Use `--social-radius 300 --social-count 2` to apply the same social mob filter from the CLI.

The bot selects a mob and attacks through the normal melee approach. It counts a kill and queues its drops when it observes the target die after a local hit with no observed competing damage during that engagement. Recent attackers are cleared before queued drops are collected; an attack during collection interrupts the sweep before another pickup starts. It approaches a drop until pickup range without explicitly stopping, then recalculates the nearest remaining queued drop after every pickup. The client’s player-specific pickup event confirms loot. The bot refreshes inventory counts separately. It rests when health falls below 55% by default, after dealing with eligible recent attackers. Use **--rest-mp-below PERCENT** to enable MP-triggered resting. The default time limit is 30 minutes. The run ends when it hits its limit, the character dies, or the session ends. Press Ctrl+C to stop a run.

Progress goes to standard error. The terminal summary is JSON and includes confirmed kills, loot quantities excluding Adena, unconfirmed pickups, and time per phase.

## Regression checks

~~~powershell
.\.l2c1\bot-venv\Scripts\python.exe -m unittest -v c1bot.test_regressions
~~~
