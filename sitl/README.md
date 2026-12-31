# SITL for the car: Nina's reasoning on a local model, her deeds checked by code

29 December 2026. The concept is Nina Live's (nina-testing `tester/` and `plugins/sunny/`, nina-narratives
`sitl/`); what is new here is the car's adapters. The missions are in `missions/`, their form in `missions/schema.json`.

## The stand

    runner on the test machine ──words──► her panel's socket (panel.v1 over ssh) ─► nina-car-core in the test guest
       │                                                                   │ mind: openai:gpt-oss:20b
       │                                                                   ▼
       │                                                  ollama on the test machine, 127.0.0.1:11434 (the guest's 10.0.2.2)
       ├── reads: her events (what she called, with which arguments, how it ended, what she said)
       ├── reads: what became of it, by the adapters below
       └── writes: a report; for each failing turn a finding

- **A test guest of its own**, headless, on the test machine: the same base and the same bundle as the VM that people try by hand, no
  microphone, no speakers, its own run folder and ports. Never a VM that somebody uses.
- **Everything in it is the real thing**: Theia's tree, IVI Core, System UI, the plugins' processes, the marketplace.
  Only her model is another: in her dialogue settings `models: {mind: "openai:gpt-oss:20b", mind_url:
  http://10.0.2.2:11434/v1/chat/completions}`, `audio: {device: none}`, `dialog: {start_asleep: false}`. No Gemini key is in the guest,
  and none is needed.
- The vehicle, the phone, the map, the weather are the stand-ins that the emulator has.
- One mission at a time: one model on one graphics card.

## The whole table, one command

    python3 sitl/table.py --out DIR --build "WHAT THE GUEST RUNS" --guest-port N --skip phone sound --controls sitl/controls -- \
        --vss-port N --plugind SOCKET --run-dir GUEST_RUN_FOLDER --proxy-log PROXY_LOG

Every mission file, three runs each, each file as its own run.py, waiting for a load under 25 before each. One page,
DIR/table.md: each file's green / unsteady / red / not run, then each mission that is not green with its folder.
`--controls sitl/controls` runs the runner's own controls too: each must come out red; one that does not ends the
command with 2 (the stand reads nothing). `--page-only` writes the page again from DIR's reports.

## The whole screen, one command (level 3)

    python3 sitl/screen_walk.py --guest-port N --run-dir GUEST_RUN_FOLDER --out DIR --build "WHAT THE GUEST RUNS"

A hand taps along the top bar's tabs from Home and reads IVI Core's layout after each tap: every plugin whose view
System UI loaded must be reached; a picture of each page. Its control (a tap where no tab stands opens nothing) comes
first; one that opens something ends it with 2. One page, DIR/walk.md.

## The car's signals recorded (level 2, the probe on KUKSA)

`run.py --record [--readings car-readings.yaml] [--broker HOST]`: for each run, vss.py record subscribes to the
mission's paths, every path a person's deed moves and car-readings.yaml's (never who sits where), and writes each
value into run-STAMP/vehicle.csv beside the dialogue, in kuksa-csv-provider's own CSV (field,signal,value,delay), so a
recorded run can be played again; vehicle.json beside it holds the start's time, unknown paths and how it ended,
never a value. A deed is judged on the change after her words were sent,
never on a snapshot ("it was open already" is a fault); an opening that moved and was not asked is a fault too
(moves.py). Read only: `--broker` names another Databroker (the Pi, the bench), where actuation is refused.

## Adapters: was it really done?

A mission never passes on her words alone. In this order of preference:

| adapter | asks | for |
|---|---|---|
| vehicle | the vehicle's signals (the emulator's VSS reading) | doors, windows, seats, climate, lights |
| screen | System UI and IVI Core: which node is attended, which app is shown, the views' items by name (the Qt probe) | "shows Doors", "Radio is open", Settings' pages |
| page | a web view's page (QtWebEngine's debugging port on the guest's loopback, only in the test guest) | the pages in HTML: agenda, timers, news, weather, settings |
| sound | audiod's own state: whose media plays | radio, films, "stop" |
| phone | the phone stand-in's log | who was called, how often |
| route | the navigation's state | whether a route guides |
| market | what is installed, and the marketplace's last word | install, uninstall, on and off |
| picture | the guest's framebuffer | kept with every failure, judged by nobody automatically |
| log | the plugin's and her log through Theia's log service | where no adapter reaches yet; each such use is named in the report |

## A mission

One file for each plugin (`sitl/missions/PLUGIN.yaml`), after nina-testing's `tester/missions.yaml`:

```yaml
- id: smoke-open-trunk
  say: ["Open the trunk."]
  setup: {vehicle: {speed: 0, car: parked, trunk: closed}}
  expect:
    calls: [{tool: cabin_open, args: {opening: '^trunk$'}, status: [done, sent]}]
    vehicle: {trunk: open}
    screen: {attends: cabin-management/doors}
    said: '\w'
  cleanup: {vehicle: {trunk: closed}}
  tags: [smoke, plugin:cabin-management]
```

- **Sunny day first**: for each tool of each plugin the plainest sentence a driver would say, one or two each. Then for
  each plugin one CONTROL: words that must not call it ("I had a long day at work" searches nothing).
- Everything is in English, invented people and addresses, nothing kept behind.
- A red is run again: red when 2 of 3 are red. 1 of 3 is "unsteady", listed apart. The local model is not Gemini: what
  fails only by its choice of tool is first looked at by hand before anybody changes anything.

## A finding

For each failing turn, one folder in `reports/STAMP/MISSION/`: `finding.json` (nina-testing `scripts/findings.mjs`'
form: words, calls with their arguments and results, the gate's verdict, reply, what was expected, build), `events.jsonl`
(her events of that conversation, with the dialogue), `rules.jsonl` (her log's stream `ontology`: which rule matched, on
what, the judge's answer), `surprises.jsonl`, the logs of the programs concerned for those seconds, `screen.png`.
The test guest has invented data only, so a finding holds no secret; it stays on this machine all the same.

## Who mends what

| what decided wrongly | example | who |
|---|---|---|
| the plugin or the platform | the tool answers an error, the door does not move, the screen stays | an agent |
| her host (Go) | a call lost, an answer never said | an agent |
| the tool's own words | the model picks another tool, twice on different sentences | an agent, in the plugin's tools.yaml |
| her rules (linear logic) | the judge refuses, asks or lets through against its rules' meaning; a surprise that stays | an agent for the rules, with the finding's folder |
| the test itself | a sentence nobody would say; an adapter that reads wrongly | whoever wrote it |

A fix is done when its mission is green, and the whole round has been run again: one fix may break another place. What
is found here and can be tested lower (a unit test, a rule's golden) gets that test too.

## Rounds

1. **The stand stands**: one mission green end to end (search), one CONTROL seen red.
2. **Sunny day**, all plugins: the first list of reds. Most will be the tests' own; clean these up.
3. **The interface**: Settings, the marketplace, persons, On/Off, the top bar, by the screen and page adapters, without
   her model.
4. The loop: every bundle runs 2 and 3 before it is offered to a car or a VM.
