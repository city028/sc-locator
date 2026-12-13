# SC Locator — findings

Working notes from building and debugging this against the live game.
Everything below was verified in Star Citizen, not assumed.

## The debug HUD

Enable in the console (`~`) with **`r_DisplayInfo 2`**. It resets every time the
game restarts.

The HUD prints several position rows in **different reference frames**:

| row | frame | units |
|---|---|---|
| `Zone: ObjectContainer-… Pos:` | ship / building interior | m |
| `Zone: <body> Pos:` | planet | **km** |
| `Zone: SolarSystem… / Root Pos:` | system | km |
| `CamPos Planet Zone:` | **planet, metres, full precision** | m |

The `CamPos` row is the one to use. Reading the interior or system rows
silently reports a position in the wrong frame — the interior row would place
you ~20 m from the planet core. The parser identifies it by carrying both
"Planet" and "Zone".

**On foot the `CamPos` row can vanish** (microTech, 2026-10-11, walking out of
a ship). The `Zone: <body> Pos:` row stays, in the same planet frame, in km to
four places — 0.1 m, plenty for a waypoint. Its |pos| − Radius agreed with
ElevationUnderCam + Altitude to 0.07 m. It is used only when `CamPos` is
missing, and is told from the ship, container and system rows by its name
matching the `Planet:` row (or the body table, if that row is unread).

`Planet:` and `Radius:` rows exist and are authoritative. Verified identity:

```
|CamPos| - Radius == ElevationUnderCam + Altitude     (matched to 0.0 m)
```

Body names vary in form for the same body — `nyx1`, `OOC Stanton 4 Microtech` —
so they are canonicalised before use.

## The HUD block is pinned to the top-right corner

How far down the `CamPos` row sits depends on how many rows precede it, and
that **changes with location and graphics settings** (Nyx showed an extra
GI/Reflections line that microTech did not). A region calibrated in one place
silently stops working in another.

So the capture region snaps to the top and right screen edges rather than
trusting measured offsets. OCR also drops the last glyph or two of each row,
which truncates the final coordinate if the right edge is not at the screen
edge.

## OCR is unreliable and fails in specific, repeatable ways

All observed live, all handled:

- **Bright backgrounds lose the fix, and no global cut-off can fix that.**
  The HUD is light text and a sunlit planet surface is light too, so no single
  brightness value separates them — the old threshold inverted the bright
  ground into a solid black block that swallowed whole rows.

  Text is now found by **local contrast**: each pixel is compared with the mean
  of its own neighbourhood (`contrast_radius`), and counts as ink if it is
  `contrast_cut` brighter. Background brightness then stops mattering. Measured
  on ten frames captured over Euterpe:

  | | fixes | with ground height |
  |---|---|---|
  | global threshold ladder | 1/10 | 0/10 |
  | local contrast | 8/10 | 6/10 |

  The ladder is kept, now over `contrast_cuts`: local contrast is not
  unconditional, and a glaring background still needs a lower cut.
- **Decimal points vanish**: `-261592703280` is `-261592.703280`. Coordinates
  always carry six decimals, and nine digits exceeds the largest body radius,
  so a long digit run with no point is unambiguous.
- **Zeros read as 6 and 8.** The `Radius` row is the worst affected — one
  session produced 13 different values for a true 1,000,000.

  **For a body in `BODY_RADII`, the table decides and the reading is ignored.**
  Voting on noise only picks the least bad of several wrong answers: a session
  on Euterpe settled on 213,601 m against a true 213,000 m and carried that
  601 m error into every height. The table is exact; the reading never is.

  The table value is applied whether or not the position agrees with it, so the
  plausibility gate judges each fix against the body's real size. Conditioning
  it on agreement left an unreadable `Radius` row falling back to
  `default_radius`, whose window spans 100 km–50,000 km — which is how a fix
  4,000 km from Clio was once accepted and saved as a waypoint.

  **The table can itself be wrong, and the heights can say so.** Crusader's
  entry reads 7,450,000 m where the HUD prints 7,450,010 m, and the HUD's own
  height values satisfy the identity exactly against 7,450,010 and miss by
  exactly 10 m against the table. Ten metres on a 7,450 km body is nothing to
  navigate by and everything to the identity check, so making the table
  authoritative silently threw away every height reading on Crusader.

  So where the two height values agree with the frame's radius and disagree
  with the table's, **the reading wins** — that is evidence, where preferring
  the table is assumption. A frame that cannot tell them apart leaves the
  table in charge, which is what guards against the noisy readings the table
  was introduced for.

  For a body the table does not know, the old rule still applies: readings that
  the position contradicts are dropped, then the roundest wins (game radii are
  round numbers; OCR noise destroys roundness). Readings are collected for
  known bodies too, since they are the only source if a table entry is ever
  distrusted.
- **Colons read as `i`, `l`, `1`, `;`, `.`** — `Planet:nyx1` became
  `Planetinyxl`.
- **Letters read as digits**: `S0` repairs to `50` and would shift every later
  coordinate, so a number must be ≥3 chars and fill most of its token.
- **Rows fail independently.** The `Planet:` row is not the `CamPos` row and
  need not survive the same threshold, so a frame can carry a perfect position
  and no body name at all. That parses as `"unknown"`, which is not a body.

  Worse, the name itself OCRs badly. The repair table catches `nyxl` and
  `micr0Tech`, but not `microTecn` or `rnicroTech` — and each unrepaired
  variant is a *different body* to anything that filters by body.

  Both emptied the waypoint panel whenever the view changed in flight, and a
  save during one of those frames would have been filed under a body that does
  not exist. So **a new body name must repeat for `PLANET_SWITCH_FRAMES`
  frames before it is believed**: a garbled name rarely repeats identically, a
  real body change always does. Keeping the old body also keeps its agreed
  radius, and with it the height, instead of dropping to `default_radius`.

  Confirmed in the wild — a live session logged `planet row unread - keeping
  clio` while the threshold ladder was churning between 150, 120 and 190.

  **Keeping the body means keeping its radius too.** A name that does not
  resolve makes `parse_readout` fall back to `default_radius` and mark it
  unknown — and an unknown radius widens `plausible` from 0.9x–5x the body to
  100 km–50,000 km. Restoring the name without the radius therefore let
  through exactly the readings that gate exists to reject: a fix 2,712 km from
  Clio's centre was saved as though a 1,000,000 m body made it reasonable,
  giving a waypoint with a 1.7 million metre height. Only the fallback is
  replaced, never a radius actually read from the HUD — the Radius row is
  independent of the Planet row and is often right when the name is not.

  Both faults reached the saved file before they were noticed, which is the
  real lesson: a bad frame does not announce itself, it just writes a waypoint
  that looks ordinary until the numbers are read. `h` far outside a few
  thousand metres, or a `planet` that is not a real body, are the tells.

- **The body name is the worst-read row of all.** Of the names logged up to
  2026-10-14, 770 distinct ones in 2,631 readings matched no body: `pyra5`,
  `pyroa5`, `pyro55` for Pyro V, `gocstanton1hurstan` for Hurston,
  `gocstantonlaarie1` for Arial (`OOC_Stanton_1a_Arial`). An unmatched name
  used to become the body, even as the first reading of a run. Now a name the
  table cannot place goes to `fuzzy_body`: the body whose name it holds at a
  similarity of 0.8 or more, 0.05 clear of the next, in the system the name
  itself is written in (`py...` for Pyro, a damaged `stanton` for Stanton).
  Pyro's planets are printed by number, so their letters cannot tell Pyro I
  from Pyro V (`pyroa5`: 0.89 against 0.91) and the first digit 1-6 decides.
  "(Load Complete)" runs into the name and once matched the moon Adir, so the
  name is cut where it starts. That recovers about 2,260 of the 2,631. A name
  still unmatched is never believed: it counts as an unread row. Changing body
  still takes `PLANET_SWITCH_FRAMES` identical readings, so a rare wrong match
  changes nothing. A body missing from `SYSTEM_BODIES` now reads as unknown
  until it is added.

## Hotkeys do not work, and will not

Star Citizen (Easy Anti-Cheat) blocks other processes from receiving keyboard
input while it has focus. Tested exhaustively:

| approach | result |
|---|---|
| pynput keyboard hook | blocked |
| `GetAsyncKeyState` polling | blocked while game focused |
| `RegisterHotKey`, normal | registers, never delivers |
| `RegisterHotKey`, elevated | registers, never delivers |

Confirmed not to be a keyboard or key-code problem: with the game focused, no
key is seen; with any other window focused, every key reads correctly. The
whole chain (register → real keystroke → handler) works outside the game.

**Do not pursue this further.** Defeating the anti-cheat input block is both
fragile and not worth doing. Use the pin.

Reasonable objection, raised more than once: the NVIDIA overlay answers
`ALT+Z` while the game is focused, so the block is clearly not absolute. It is
not — NVIDIA ships a kernel-mode component and is explicitly allowlisted by the
anti-cheat vendors. Nothing a user-mode Python process can do reaches that
position, and all four approaches above were user-mode.

The bindings are still configured and registered, as a best effort: they work
whenever the game does *not* have focus, which covers most waypoint admin.
`panel` defaults to `<alt>+7` rather than `<alt>+8` only to avoid colliding
with the `save` binding already in `locator_config.json`; two actions on one
combo silently collapse into whichever registers last, so that case is now
logged.

## Heights are only trusted when the HUD contradicts itself nowhere

The `Radius:` row also carries `ElevationUnderCam` (terrain height over the
reference sphere) and `Altitude` (height over that terrain). Height over
*terrain* is the useful one in flight: landed on Nyx, the HUD reads 407.6 m
over the sphere and 13.7 m over the ground.

Unlike `Radius`, neither has a roundness heuristic or a lookup table to fall
back on, so there is no way to tell a good reading from a mangled one in
isolation. The identity is the whole defence:

```
|CamPos| - Radius == ElevationUnderCam + Altitude      (exact in game)
```

Both are parsed, the sum is checked against the position, and **both are
dropped if it fails** — a 0 read as a 6 breaks it by hundreds of metres. A
failed check never rejects the fix itself, only the heights, and logs once.

**A failed check refuses a save, though.** Dropping only the heights assumes
the heights are the mangled half, and nothing in the identity says which side
is wrong. At Everus Harbor it was the other side: the heights read 147.8 km
over the sphere on frame after frame while `CamPos` came back 822 km, then
1,030 km, then 107 km, and the save took the position at 1,030 km — a waypoint
117 km from the station, labelled `sphere` and otherwise indistinguishable from
a good one. The live readout can afford a wrong frame because the next one
replaces it; a waypoint is a durable record, so `save_waypoint` now refuses
while the last frame's heights contradict the position, and says so. The cost
is pressing save again a second later.

The refusal follows the **latest** frame rather than `HEIGHT_HOLD_SECONDS`.
The hold exists so the displayed line does not flicker, and a held height is
evidence about the frame it came from, not about this one — accepting a save on
a held height is exactly the hole this closes, because the position garbles
frame by frame while the heights sit still.

It is still evidence rather than a requirement: heights that do not parse at
all contradict nothing, and a save with no heights goes through as before.
Deep space and any body whose rows will not read have to stay markable.

**Height over the reference sphere is not a number a player can use.** A hangar
standing on the ground at microTech reads 1,771 m. So a save records the
terrain's own elevation and how far above it you were, and `list` reports those
instead — "on the ground", or "air 820 m" for one taken in flight. Waypoints
saved before this fall back to the old figure, labelled `sphere` so it is not
mistaken for a height above ground.

They are recorded only when the identity below held. A waypoint with no height
is better than one with an invented height.

**Lead with height above the ground, not with the ground's own elevation.**
`ElevationUnderCam` is the terrain *below* you, which is beside the point once
you are any distance up: 900 km out from Calliope it reads 55 m while your
altitude reads 955 km, and a line that led with the 55 m put the wrong number
in front of the reader.

**Hold a believed height for a few seconds.** The identity check fails on some
frames and passes on others, and dropping the heights the instant one failed
made the line alternate between two different quantities several times a
second — "55 m" one frame, "955 km over reference sphere" the next — which
reads as the altitude itself jumping about. Holding for `HEIGHT_HOLD_SECONDS`
rides out the failures, and because both forms of the line now lead with the
same quantity, the fallback differs by metres rather than by a factor of
17,000.

**A large altitude is not a mistake.** Stations in low orbit, asteroid bases
and other structures are ordinary places to mark -- Port Thresler sits 124 km
above microTech -- so the height is reported plainly rather than flagged. An
earlier wording called anything over 25 m "air", which read as a warning about
a reading that was in fact correct.

Deep space proper is a different matter: see "Still open".

Heights need a shorter dropped-decimal rule than coordinates. They carry the
same six decimals but are far smaller, so an altitude under 10 m leaves only
seven digits once the point vanishes (`13710187` is `13.710187`) and never
trips the nine-digit coordinate rule.

**Match labels on the part that survives, not the whole word.** The outer
letters are the ones that go. One session produced `ElevaticnUnderCam`,
`ElevaticnUndegCam`, `Glevationundercan:.` and `ElevationUnderGam:` — E read as
G, C as G, m as n, and in seven frames of ten the *o* of "Elevation" as a c.
Pinned to the full label, elevation went unread on every frame, so the live
readout showed no ground height at all while `Altitude` was sitting there
legible. The anchor is now just `levat`, which survived all of them.

The same applies to `Radius`. Its digits garble into `Zi3666.G6G6G@`, so
`find_region` corroborates that row by its label rather than by a parseable
number — demanding a number meant it located nothing. Quoted HUD text in a chat
window carries no Radius row at all, so the label alone still rules it out.

Reach the number over `[^\d]` rather than a class of plausible separators.

**Elevation can be negative; keep its minus.** Ground below the reference
sphere -- a frozen sea on microTech, 6 m over the sphere while standing on
the ice -- prints a negative `ElevationUnderCam`. Skipping `[^\d]` to reach
the digits passed over the minus as if it were a separator, so -2.25 + 8.25
read as 2.25 + 8.25 and the identity failed on every frame: no heights shown
and every save refused. The skip is now lazy and the number may start with a
minus. Altitude is never negative, so it is left as it was. Fixed in v1.0.1.

Watch the separator class when matching these labels. A colon also OCRs as
`1`, so a pattern that allows whitespace *before* the separator lets the class
eat the value's first digit: `Altitude 13.710187` silently reads as `3.710187`.
A real colon sits flush against its label, so match it there and nowhere else.

## Do not OCR when the game is not running

Each miss costs one Tesseract process **per threshold in the ladder**, not one
per tick — four, by default. One idle session logged 2,365 misses, so roughly
9,500 Tesseract processes against an empty desktop. That churn is the likeliest
cause of the heap corruption (`0xC0000374`) Tesseract was seen dying of.

So the capture loop looks for `starcitizen.exe` first and skips the grab
entirely when it is absent, polling at `idle_interval` instead. Verified
against a live process list.

This fails **soft** on purpose: an unreadable process list returns "cannot
tell", which is treated as running. Only an explicit "not running" idles the
loop, so a detection fault can never stop the program working — it can only
make it slower.

The status it produces is worth having on its own. "No game" and "game up but
no HUD" used to look identical; only the second one is something you can act
on.

## Star systems

The HUD does name the system, but not where you would expect. The planet zone
row is written `Zone: OOC_Stanton_4c_Euterpe` ("OOC" is Object Container), and
"Stanton" survived OCR in every frame of a ten-frame sample. The `Planet:` row
carries the same name and returned "Stanten" every single time, o read as e --
so the row already being parsed is the wrong one to take it from.

Two rows that look promising are not:

- `Zone: SolarSystem_871500387367` is an instance id, not a name, and it
  differs between sessions. Useless for identifying a system.
- `Current player location : FOB Abandoned Stanton4c FOB2` has the system in
  it, but its label garbles badly ("logatiogy", "locazion").

And it is not always there at all: Nyx prints `Zone: nyx1`, with no system
anywhere on the row.

Between bodies there is no body row at all, so in Nyx nothing named the
system and the star map stayed on Stanton, with no cross for follow me
(2026-12-13, at PSS Lambda). The location row names it (`Current player
location : AsteroidClusterBase Nyx Social Keeger 004`), but it starts left of
the capture region (near 62% of the screen width, the capture at 69%), so it
is never read; reading it for the system was tried and removed. The local zone row
names Nyx too, inside the capture: `Zone: Hangar_XLTop_Rest_Nyx_900261019051`.
With no body fix the system now comes from the zone rows (`zone_system`: a
whole word that is a known system, so "Pyrotechnic" is not Pyro). The
system map always fits your cross as well: at Lambda you are six times farther
out than nyx1, the only Nyx body with waypoints.

So **the body-to-system table is primary and the zone row is the fallback**,
for bodies added in later patches rather than for the ones already listed.
Every body in `BODY_RADII` has an entry, which a test enforces. Waypoints saved
before systems existed are given one on load, by table lookup on their body; a
body the table does not know is left without one rather than filed under a
system it may not be in.

## A body's zone reaches a very long way

`plausible` used to require a position within five radii of the body, and an
unread radius widened that only to 50 Gm. Both were guesses about how far a
zone extends and both were wrong by orders of magnitude: a real reading
**55.85 Gm from Crusader** — whose own height values agreed with it to 0.000 m
— was thrown away, leaving no fix at all across a vast stretch of space.

That cuts both ways, and the other side needs its own answer: if a zone
reaches that far, then being inside one says almost nothing about where you
are. "stanton, crusader" is a useless thing to print at 55 Gm.

So there is a **space line**, `space_line_m`, 100 km over the reference sphere
by default -- the Karman line idea, an arbitrary height that makes the answer
useful. Above it the readout says `In Space near <body>` instead of naming the
body as your location. The nearest body is still named, because whose zone you
are in is the only bearing available out there.

It is measured over the reference sphere rather than over terrain, because the
sphere height can be worked out on every frame; a line that moved with whether
the HUD's height values parsed would flicker between "at the body" and "in
space".

**This line changes what is printed, not where a waypoint is saved.** A
station in low orbit keeps its latitude, longitude, orbital marker and height,
all of which are useful and correct there.

A second line further out, `far_line_m`, *does* decide the frame a save goes
to -- see "The planet frame turns; the system frame does not". Two lines, two
jobs: this one is about what to call where you are, that one about which frame
the place holds still in.

There is no proximity ceiling now. The floor still says you cannot be inside
the body, and one absolute ceiling catches magnitudes no coordinate in the
game reaches. Readings far from a body are corroborated by the height identity
instead, which is evidence rather than an assumption about geometry.

This also corrects an earlier conclusion recorded here: a waypoint 2,712 km
from Clio's centre was called an implausible position. It was not — that
distance is ordinary. What was wrong was its radius, which had fallen back to
`default_radius` because the body name did not resolve.

### What stations actually sit at

Measured here, not looked up: starcitizen.tools publishes no altitude for any
of them.

| place | body | over the reference sphere |
|---|---|---|
| Port Thresler | microTech | 124.24 km |
| Everus Harbor | Hurston | 147.79 km |
| Grim HEX | Yela | 373.38 km |

A working guess that 100-200 km covers every station in orbit held for the
first two and **failed on Grim HEX at 373.38 km** — 2.2 Yela radii out, because
it sits in the asteroid ring rather than in low orbit, and the ring is where it
is. There is no narrow band to key anything off. The 100 km line is a floor and
nothing above it is bounded.

**Grim HEX is fixed in Yela's rotating frame**, as Everus Harbor is over
Hurston. Five saves taken while seated in a hangar, spanning 5 min 16 s:

- the entire spread in `r` was **10 cm**; the largest separation between any
  two of the five, **15 cm**
- a non-synchronous orbit at that radius would have been unmissable — 7.2 km
  between two saves twelve seconds apart, on a two-hour period

The asteroids drift past the windows and the `Zone: Root` row changes
continuously, while the Yela-frame position does not move at all. The reason
is the one in the section below: Grim HEX turns with Yela, so it holds still
in Yela's rotating frame and sweeps in the static system frame. An earlier
note here explained it as Yela orbiting Crusader and carrying the station
along -- that was a guess, and nothing here has measured any body orbiting
anything.

That 15 cm is also **the measured precision of the whole chain** — capture,
OCR, parse — for an observer who is not moving, with every one of the five
readings corroborated by the height identity. Anything under a metre is noise
rather than movement. The terrain figure came back identical, 48.78125 m, on
all four saves that were kept.

## The planet frame turns; the system frame does not

This decides which frame a waypoint belongs in, and it was found by accident.
Two readings of the same jump point, 28 s apart, with the ship parked:

| | |
|---|---|
| xy angle | swept 0.589 deg |
| z | constant to 1.3 mm |
| `r`, the distance to Crusader's centre | constant to 1.7 cm |

A rotation about the spin axis turns the angle and leaves `r` and `z` alone,
which is exactly what that is: **the planet-local frame rotates with its
body**, at 0.02104 deg/s on Crusader -- a period of about 4.75 hours.

Two conclusions, both load-bearing:

**Planets do not orbit.** An orbit moves the body's centre, which would change
`r` from a static point. It changed 17 mm in 28 s. The star map shows the same
thing, and this is the measurement that agrees with it.

**The system frame is static.** Parked at the jump point, nine readings of the
`Zone: Root` row over 52 s: `moved 0.000 m`, every one, at the row's full
resolution of 0.1 m. Rotation would not have given a steady value at all --
25,542 km/s at that radius is 127,711 km per log interval against a 100 km
lock limit, so the lock would have broken on every frame. `SYSTEM_LOG_SECONDS`
exists to make that measurement repeatable.

So the two frames differ by a pure rotation about the spin axis, and a
waypoint is only valid in a frame where the thing it marks holds still:

| what | holds still in | why |
|---|---|---|
| ground locations | planet frame | they *are* the body |
| Everus Harbor, Grim HEX | planet frame | synchronous, so they turn with it |
| jump points, Lagrange stations | system frame | they do not turn with anything |

**The discriminator is co-rotation, not distance.** Distance is only a proxy
for it, and `far_line_m` is where that proxy is drawn: everything measured
that co-rotates is at or below 373 km, everything measured that does not is at
or above 6.66 Gm. A save above the line goes to the system frame, which is the
deep-space path that already existed for a ship parked between bodies.

Nothing below the line changed, which is the point. The planet frame keeps the
latitude, longitude, orbital marker and height that make a found location on a
planet findable again, and that is the part that was tested in game and works.

One more thing falls out of a centre that does not move. The jump point's `z`
reads 20,198,394,751.8 in the system frame and 20,198,395,410.921 in
Crusader's -- agreeing to 3 parts in 10^8, which places Crusader's centre at
`z` within about a kilometre of zero and confirms the spin axis is parallel to
the system frame's. The xy half needs two readings at different spin phases,
and would eventually allow converting a waypoint from one frame to the other.

## Orbital markers

The six OMs sit at the same points over every body, so which one is nearest a
waypoint is **geometry, not something to read or store**:

| marker | where |
|---|---|
| OM-1 / OM-2 | north pole / south pole |
| OM-5 / OM-3 / OM-6 / OM-4 | equator at longitude 0, +90, 180, -90 |

That matches the frame `to_latlon` already reports in — latitude `asin(z/r)`,
longitude `atan2(y, x)` — so the nearest marker falls out of coordinates every
waypoint already has. Computing it rather than storing it means waypoints saved
before this existed have one too, and it can never go stale against the file.

It is shown **with or without a fix**, because it is a property of the target
rather than a reading: deciding which OM to jump to is exactly what you do from
orbit, before any position is available. The distance beside it is how far is
left over the ground after dropping from that marker, which is the part that
decides whether the choice was right.

## The overlay

Star Citizen must be in **Borderless Window**; nothing can draw over exclusive
fullscreen.

**Staying on top.** `-topmost` set once was not enough: switching programs could
lose the overlay for good — another topmost window (Discord, Steam, GPU
overlays, Task Manager) or the game's own display change landed above it, or
Win+D minimized it, and with no taskbar button or alt-tab entry there was no
way back. The refresh loop now re-asserts topmost four times a second and
restores it if minimized. Restoring from minimized activates the window even
with `SW_SHOWNOACTIVATE` and `WS_EX_NOACTIVATE`, so focus is handed straight
back to whatever had it. Skipped while a dropdown menu is open, or the panel
would cover its own menu.

It lives in the **bottom-right** corner, for two reasons: the game shows little
there, and the capture region is top-right — an overlay inside it reads its own
text back as a fix.

Collapsed it is just a status pin:

| colour | meaning |
|---|---|
| grey | game not running |
| amber | game up, no HUD — press `~`, then `r_DisplayInfo 2` |
| green | fix live |
| amber | fix going stale |
| red | capture error |

- **Left-click the pin saves.** It keeps working mid-flight. Since 2026-12-13
  it takes the place at the click and opens the New waypoint window (the Edit
  window's fields), written only on SAVE: before, every detail meant
  right-click, find the waypoint, Edit. No field has focus when it opens, as
  F is held to click and would be typed into the name. The panel's SAVE and
  the hotkey still save at once, auto-named.
- **Right-click opens the panel**, for naming, retargeting, renaming and
  deleting. Right-click again, or CLOSE, collapses it.
- Collapsed there is no room for a readout, so the result of a save appears
  beside the pin for a few seconds. Without it a click gives no sign of whether
  it worked, and that silence has cost whole debugging rounds.

Things that are easy to get wrong here, all found the hard way:

- Buttons must fire on **press, not release**, and not through `command`. A Tk
  button only fires once it sees press *and* release inside the widget, and
  over a fullscreen game the release goes astray: the press lands and the
  button never fires.
- The window background is set transparent while collapsed, which on Windows
  also makes those pixels click-through — so the pin floats with no card
  behind it and the space around it still belongs to the game. **Nothing
  inside the pin may be painted in that transparent colour.** The pin's inner
  hole was, which put a click-through hole in the exact middle of the pin, and
  clicks on its centre passed straight to the game.
- The window is **anchored by its corner, not its top-left**. Tk grows a window
  right and down, so a readout one line longer walks the panel off the right of
  the screen unless the anchored corner is reapplied on every resize.
  Reapplying it is not enough on its own (2026-10-14): a block opening after
  the panel (survey, target, report, rename) still grew the panel down past
  its corner. `wm geometry +x+y` only takes effect when Tk next idles, and
  `keep_on_top` ran first in the same tick; its `SetWindowPos` reports the
  window's old position back to Tk, which then kept the old top. Opening the
  panel escaped it only because the position was applied twice there.
  `reposition` now calls `update_idletasks()` straight after the move.
- **The panel must not resize at all.** A Tk `Label` sizes itself to its text,
  so the readout gaining a line when a target is set, or widening when a
  distance grows a digit, resized the whole window under the user — jarring,
  and it happened on ordinary frames. The readout now has a fixed box
  (`READOUT_COLS` × `READOUT_ROWS`) that the longest output it can produce
  still fits, and the status line has a fixed height. Tk clips silently, so a
  test asserts the worst case fits rather than trusting it. The panel now holds
  one geometry across a live session.
- The readout leaves out its own status and flash lines inside the panel: the
  panel has a line for both, and repeating them there changed its height frame
  to frame. Console mode still shows them.
- An empty waypoint list looks exactly like a fault, which is how filtering it
  to the current body was reported. The panel now lists **every** waypoint,
  grouped under `system / body`, with the body you are on first.
- Distance and bearing are shown only for the body you are on. Coordinates are
  planet-local, so a distance to a waypoint on another moon is not merely
  unhelpful, it is not computable; those rows show `--`.
- The readout leads with **where you are**, in the order it is wanted:

  ```
  Current location: stanton, euterpe
  Status: fix live
  FOB Abandoned Stanton4c FOB2
  LAT   -0.835
  LON +119.609
  H   457 m ground / 7.8 m up
  ```

  A stale fix is reported on the status line rather than as a marker on the
  location: the location is where you are, not how fresh the reading of it is.
  The status line is the only place the overlay explains itself now, so every
  health it can report has a caption and a test fails if one does not.

  The third line is the game's own `Current player location` row. Its label
  garbles every time ("logatiogy", "logation", "locazion"), so the match
  anchors on "player" and skips the next word whole.

  The value is not clean either, which only showed up once it was on screen
  for a while: **twelve frames of one unmoving location produced six different
  strings** — "NewBabbage" read as "KewBabbage" and "RewBabbage", "LZ" as
  "12", one reading as "Heyfphhrge", one with a stray leading ";". The line
  flickered between misreadings of a name that had not changed.

  Two things fix it. The row says the name twice, the second time in brackets
  (`Stanton4 NewBabbage (LZ : Stanton4 NewBabbage)`); only the first is kept,
  which halves the text that can garble and collapsed four of those six
  readings into one. And a new name must repeat before it replaces the one on
  screen, the same rule the body name uses — a garbled name rarely repeats
  identically, a real move always does. Two frames rather than three, because
  moving between places is far more common than moving between bodies.
- **"In Space" is only said when it is true.** Between bodies and "you forgot
  `r_DisplayInfo 2`" both produce no fix and used to look identical. Two or
  more debug-HUD-only rows being readable means the HUD is up, so no position
  means no body in range; otherwise the HUD is off and it says so. The old
  no-fix message sent you to `calibrate`, which is almost never the reason.
- The readout is two blocks with a rule between them, and another rule before
  the waypoint list: where you are, where you are going, what you have saved.
  Each block has its own fixed size (`LOCATION_ROWS`, `TARGET_ROWS`), for the
  same reason the whole readout did — a block that grows a line resizes the
  window.
- The target block is **never empty**. It has a fixed height and a rule above
  it either way, so returning nothing left a gap that read as a fault rather
  than as nothing to show. Without a position it names the target anyway: the
  target is not a reading and outlives the fix.
- **TARGET is a toggle**, and its label says which way it will go — it reads
  UNTARGET when the selected waypoint is already the target. Untargeting is
  the same thought as targeting and the panel has enough buttons; the label
  is what stops the gesture being hidden. The button is sized for the longer
  word so swapping it cannot resize anything.
- Group headings are lines in the same Listbox, so selection has to skip them:
  a heading is recorded with no name, and acting on one does nothing. The list
  is longer than the waypoint count now, hence the scrollbar — without one
  there is no sign that anything is below the fold.
- **The game only shows a mouse cursor while `F` is held**, which is a game
  default and cannot be changed. So every click on the overlay arrives with F
  down, and the click moves focus here — which sends those held keystrokes
  into whatever Tk widget has focus. Three consequences, all found in game:
  - A quick save that read the name field named a waypoint
    `fffffffffffffffff` (plus a trailing backtick, the console key). The pin
    therefore **auto-names and never reads the field**; the panel is where a
    name is chosen deliberately.
  - No text widget may hold focus by default. The panel opens with focus on
    the list, not the name field, or it fills with f's before it is wanted.
  - Backspace is not reliably available either, since clearing the field means
    holding F, which refills it. Hence the `X` button beside the field: it has
    to be possible to clear it with the mouse alone.
- Typing a name needs keyboard focus, and taking it takes focus off the game.
  The panel is therefore for when you are parked or alt-tabbed; the pin is what
  works in flight. Once the panel is open the game no longer has focus, so F
  should no longer be needed to keep the cursor — release it before typing.
- The cursor must be free to click at all (alt-tab, or release it in game).

Editing waypoints from the panel rather than the CLI also fixes a real bug:
a running overlay holds the list in memory and rewrites the whole file on every
save, so a CLI rename during a session was silently discarded. Both now go
through the same `add` / `rename` / `delete` helpers.

## Only one overlay at a time

Two copies ruin each other quietly, and neither symptom points at the cause:

- The second gets **no hotkeys at all** — `registered 0 hotkeys, 4 refused` —
  because Windows refuses a combo another process already holds.
- Both draw in the same corner, so the readout **ghosts**: two sets of text on
  top of each other, which reads as a rendering fault rather than two windows.

A forgotten instance from an earlier test cost a round of confused screenshots
before the process list was checked. `run` now claims a named mutex and exits
with an explanation if it cannot; `--allow-multiple` overrides it. The claim is
held in a module global for the life of the process, because a mutex handle
releases when the last reference to it goes.

It fails open: if the claim cannot be made or tested, the answer is yes. A
second overlay is a nuisance; refusing to start at all is worse. Only `run`
claims — editing waypoints from the command line while the overlay is up stays
possible.

## Backups

`save_json` keeps the last `BACKUP_KEEP` versions of each file in `bak/`,
timestamped. Thirty, not ten: ten is one session's worth of saves, and a run
of the test suite once consumed almost the whole rotation.
One overwritten `.bak` gave a single chance to notice a bad write — which was
spent, twice, during development; the second time the rotation was what got the
waypoints back.

Two details matter and both were bugs first. The counter must be zero-padded,
or `-10` sorts before `-2` and pruning drops the wrong versions. And it must be
one past the **highest** in use, never the lowest free slot: pruning empties the
early numbers, and reusing one makes the newest backup sort as the oldest and be
deleted on the very next save.

## The tests must never touch the real data

`save_waypoint` writes to disk, so a test module that loads `sc_locator` and
calls it overwrites `waypoints.json`. This happened **three times** during
development. The third time only one backup in the rotation still held the
full set, and the next save would have taken it.

Two of the four test modules redirected `WAYPOINT_FILE` themselves and two did
not, which is exactly the kind of thing that gets forgotten when a file is
added — the module that destroyed the data had never written to disk until a
new test in it happened to call `save_waypoint`.

So every test module now imports `scl` from `tests/_harness.py`, which loads
the program and points `WAYPOINT_FILE`, `CONFIG_FILE` and `BACKUP_DIR` at a
temporary directory. The harness then **refuses to run at all** if any of them
still resolves inside the project. A test that cannot run is a nuisance; a
test that quietly eats the data is not.

## Debugging

`run --log FILE` records state transitions, clicks, key events and save
outcomes. Added because silence was ambiguous: "never worked" and "nothing
happening" produced identical output more than once, each time costing a
round-trip. Any new failure path should log on its first occurrence, not only
on transition from a working state.

A click that lands beside a button is logged with its widget, so it is
distinguishable from one that never reached the window at all.

A save refused because the HUD heights contradict the position logs the
numbers that disagreed (elevation + altitude against |position| - radius, and
the radius used), so a log shows which side was misread.

`--log` belongs to `run`: `sc-locator.exe run --log session.log`. Placed
before the subcommand it is taken as the command name and refused.

The `.exe` reads `locator_config.json` from its own folder, not the project
root. A build in `dist/` therefore starts with the default capture area, not
the calibrated one: copy the calibrated `region` across (or run
`calibrate --find --save` from the `.exe`) after building. An uncalibrated,
wider area pulled in more HUD text and lost the `CamPos` row noticeably more
often (2026-10-10).

## Deep space

Planet-local coordinates exist only inside a body's zone, so a ship parked
between bodies could not be marked at all. The HUD prints a system-frame
position on two rows:

```
Zone: SolarSystem_871500387367 Pos: 22487898.6236km 37081092.2270km -4126.10m
Zone: Root Pos: 22487898.6236km 37081092.2270km -4126.10m
```

The units differ **within one row**, and not consistently: the third value was
metres near Euterpe and kilometres further out. So the suffix has to be read
per value rather than once for the row.

Two more things this row does, both found in flight rather than in the first
sample:

- **The values run together and the minus goes with the separator.** The same
  negative value was captured as `km-~73.0260km`, `km-+73.5125km` and
  `km--74.9744km`. Reading the sign from one character lost it and turned -73
  into +73 — which then made the two rows look like they disagreed, so the
  frame was thrown away. Reading it from the whole run before the digits took
  the parse rate from 4 frames in 14 to 8.
- **`Pos` reads as `Pas`**, often enough that the row pattern has to allow it.

### The two rows are not a cross-check

They look like free corroboration and are not. They are the same glyphs in the
same font, so they garble the same way. Across ten captured frames:

| | |
|---|---|
| rows agreed | 2 of 10 |
| frame00 | both read `37681092`, true value `37081092` — identical and wrong |
| frame07 | both read a truncated `4177km` |

Both agreements were on wrong values. A gate built on them would have passed
exactly the bad frames and rejected the good ones. Agreement is therefore used
only to **reject** a frame where the rows differ; it is never taken as evidence
that a reading is right.

### Time is the check that works

The true value moved smoothly — `37081092 → ...091 → ...090 → ...089` — while
a misread digit jumps 600,000 km. So a reading is believed only once it is
consistent with one already believed, and from nothing it takes
`SYSTEM_RELOCK_FRAMES` agreeing frames. Three, not two: one digit can be
misread the same way twice running, and a pair of matching errors is
indistinguishable from a pair of truths.

`SYSTEM_LOCK_KM` has to be tight. Measured flight ran about 2.4 km per frame,
and a first guess of 2,000 km let through a frame whose third value read
+882 km among neighbours at -77 km, putting the position 960 km out. At 100 km
that frame is rejected and ordinary flight still passes with forty times the
margin.

Quantum travel outruns the limit and drops the lock, which costs nothing:
**the game stops updating the Root row for the whole jump.** Euterpe to
Hurston (2026-10-14) read `22488274.2679km 37081070.9047km 614.3521km` for
226 s while the screen kept changing and the zone went Euterpe, microTech,
Crusader, Hurston. The planet-frame row kept updating throughout. On arrival
the Root row was mostly unreadable (11 of 11 frames failed in one stretch) and
misreads interleaved with good frames held off the three-frame relock for
minutes. A tracker that followed a jump's straight line through the Root row
was built and removed again: there was nothing on that row to follow.

**It moves now (2026-10-25, back 2026-11-08).** ArcCorp to Wala the Root row
updated every frame of both jumps, and every reading was refused as more than
100 km from the last, so the star map's cross stood still and then snapped to
the destination. `on_course` follows a jump again: a reading beyond the lock
is believed when it and the two before it run on one straight course (the
second step within `COURSE_DEG`, 5 deg, of the first's direction, and no
faster than twice light, as a read's time is when it finished). The speed is
not compared from step to step: it changed sevenfold between frames slowing
down at Wala. A reading off a course already believed is dropped rather than
starting a new one, so one misread mid-jump costs a frame. Replayed through
the log, 28 of that trip's 32 refused readings are now shown (two at the start
of each leg are needed to find the course), and no misread was taken: the
ones that were (`58000.0` for a value, `22925.3` for another) turn the course
or outrun light. A frozen row, as on 2026-10-14, still repeats one value and
is taken by the ordinary lock, as before.

What the star map does with the planet-frame fix is under "Where you are on
the star map".

Marking a point additionally requires the position to have held still, because
out there nothing else can contradict it: there is no radius, no terrain height
and no round number to check against, unlike every planet-local reading.

### What a deep-space waypoint has

No latitude, longitude, orbital marker or bearing — there is no surface to
measure over and no north to bear from. Only a straight-line distance, which
is what flying back to a ship needs. Distances run to tens of millions of km,
so `fmt_dist` carries the units the game itself uses out there: m, km, Mm, Gm.

The megametre tier came later, from the readings in between. Without it
everything from a Crusader mining base to a Lagrange station printed as five-
and six-digit kilometres -- `61,910.59 km`, which reads as noise where
`61.91 Mm` reads as a distance. The suffixes follow the HUD's own casing, as it
prints them on its position rows (`Pos: 22487898.6236km`).

## Where you are on the star map

A green `+` marks you on both maps, and one **follow me** switch (Settings >
Other, beside **HUD overlay**, kept since 2026-11-15) keeps both on you. It never changes the kind of view: the
system view stays the system view, a body view stays a body view (turned so
you face the viewer, and moving to the next body when you reach it). A drag
or zoom leaves it on -- the drag becomes an offset from you that travels with
you -- and ticking it again re-centres. Going elsewhere on purpose (another
system or body, SHOW ON MAP, the orbital-marker views, Go to) turns it off, or
it would pull the view back within a second.

**At system scale you sit on your body's pixels** (about 240,000 km a pixel
for Stanton), so the body's dot covered the cross; it is drawn last, labelled
YOU. Ordinary flight moves it a pixel in about three days; only a jump moves
it visibly.

**Where the system position comes from.** The Root row freezes for a whole
jump (see "Deep space"), so with a planet-frame fix under 10 s old on an
analysed body the cross is placed from that: the body's centre plus the fix
turned by the body's spin at the fix's own time (`starmap.system_point`). It
is the spin analysis's own model; parked 19 Gm out it matched the Root row to
1.5 km in distance and 1.9 km in height, and in angle once the spin was
re-anchored (see "The spin drifts"). It works only in the zones of analysed
bodies; elsewhere the Root row is used. A step faster than light is a misread
fix -- Crusader once read 77.6 Gm out among readings of 19.1 Gm -- and is
skipped, up to twice in a row.

It is only as good as the body's spin. Checked against every logged Root
reading (2026-11-08): microTech about 1 km, Wala 11 km, Nyx I 28 km, but
ArcCorp 5.6 million km -- its spin, measured once on 2026-10-05 from a 2.2 deg
arc and never re-anchored, had drifted some 150 deg by 2026-10-25, so in
ArcCorp's zone the cross sat on the wrong side of the planet.

**A fresh ANALYSE did not fix it (2026-11-08).** The new one (30 s, a 1.0 deg
arc) got where the planet was turned to right -- logged readings that day
within 1 km -- but its rate, 0.0323321 deg/s, was 0.55% fast: about 15 deg a
day of drift, worse than the 10-05 one, which was 0.28% slow. On the 10-25
readings, 2.9 million km out, it was still 145 deg off. A short arc fixes the
angle but not the rate: a read's time is when it finished, and at ~426 m/s on
the surface half a second of that is ~200 m.

The rate was found instead from the visits themselves. Each pair of them
allows a set of rates a whole number of turns apart (360 deg over the time
between): 10-05 to 11-08 every 1.2e-4 deg/s, 10-25 to 11-08 every 3.0e-4. Only
0.03215436 deg/s (11,196 s, 3.11 h) is in both. It is in bodies.json by hand,
the 11-08 analysis's angle kept: logged readings now within 1 km near the
planet on both 10-25 and 11-08, and 470-610 km at 2.9 million km on 10-25,
0.01 deg, which is the gap between a planet fix and the Root reading it is
logged with. Carried forward at this rate, the 10-05 analysis lands within
0.005 deg of the 11-08 one.

Another ANALYSE on ArcCorp would overwrite this rate with a short-arc one.

Each `system pos` log line ends with the last planet fix and its time, which
is what the two were checked against each other with.

## Body analysis

Landed on a body you turn with it, so the planet-frame position holds still
while the **system-frame** position sweeps a circle about the spin axis at
exactly the body's rotation rate. The ANALYSE button samples that position and
fits the circle. One landing gives:

- the rate and period, and the spin axis (the circle's plane)
- the body's centre in system coordinates: the circle's centre, moved along the
  axis by the ship's height above the equator, which the planet-frame position
  supplies
- the sun's declination and one phase anchor (the longitude the star was over at
  a known moment), which is all it takes to place the sun anywhere on the body
  at any time -- but the anchor drifts, see "The spin drifts" below
- the radius and diameter, from the HUD's own `Radius` row

The maths is in `spin_analysis.py` and touches no I/O. Results are written to
`bodies.json`, one record per body, with a record kept if a later run says
nothing.

**What it assumes, and how each is checked.** The star is at the system
frame's origin (confirmed by the user, 2026-10-05). The planet frame's `+z` is
the spin axis and the body turns counter-clockwise about it: true of Crusader
and now of Hurston, but a mirror-image body fits the same circle, so a single
landing cannot test it. The centre the assumption implies is compared with the
system plane instead -- bodies measured sit on it to within a kilometre -- and
the report says so when it is far off. Planets do not orbit, so the star's
direction is fixed and a solar day is exactly one rotation.

**What the mirror ambiguity costs.** It puts the centre on one side of the
circle's plane or the other, about twice the ship's height above the equator
apart. The star is so far away that this barely moves the sun: on the Hurston
run the two candidates differ by 0.0045 deg in declination and 0.06 s in the
time of sunset. So the sunset and sunrise at the analysed site are good
whichever is right, and the assumption matters for the centre's coordinates
(a Lagrange point's name would need them). It also fixes which way longitude
runs against the rotation, which matters only when the record is used at a
different longitude from the one analysed -- at the analysed site it cancels.
A second landing at a different latitude settles the first, and one at a
different longitude the second, with no assumption at all.

**Sunset is the sun's centre crossing the horizon.** What you see is the upper
edge touching it, which comes earlier by the sun's angular radius. That is
degrees at these distances, so a minute or more, and the star's size is not
known, so it is not corrected for.

**It was checked against a real run before it was built into the app.** The
sixteen system positions logged while parked at Everus Harbor on 2026-10-05
give Hurston a 2.51 h period (+/-2% from 94 s), a spin axis of exactly the
system `z`, a centre at `y` 7 m, `z` -14.5 m, and a fitted circle radius within
7 m of the 1,035,726 m the planet-frame `x`, `y` give. That agreement is the
independent check the program makes on every run: if the circle is not the right
size for the body's own coordinates, the motion is not a plain spin and the
result is `moving`, not `rotating`.

**Four outcomes.** `rotating`; `static` (nothing moved by a metre in two
minutes, so no spin to find -- a body that does not turn keeps one face to the
star); `moving` (the circle is the wrong size, so probably an orbit as well);
and inconclusive, which writes nothing.

**Why it is quick.** The system position resolves to 0.1 m and the arc grows
with the ship's distance from the axis, so a few seconds is enough to see the
circle. What limits the rate is the timestamp, not the position: an OCR cycle's
latency jitters by a few tenths of a second, which is a metre-scale error along
the arc but none across it. So the circle is fitted on position alone and the
rate regressed on time, and it stops when the rate's standard error reaches 1%.

**Misread digits.** The settling that admits a system position only refuses
jumps over 100 km, so a digit misread in the middle of the number gets through
and drags a least-squares circle. The first pass is therefore a consensus fit
(circles through triples spread across the run, keeping the one most readings
sit on), then the ordinary fit on those, then one more rejection by residual.

### First runs through the button (Hurston, 2026-10-05)

Hurston came out `rotating`: period 8957 s (2.49 h), rate +/-0.91%, axis exactly
the system `z` (tilt 0.0008 deg), centre 26 m off the system plane, circle
radius 678,354 m against 678,335 m from the planet frame. It took 19 samples
over 152 s, not the 30 s minimum: a system position arrives only every 6-12 s,
and lag stretches that, so 1% needs about 2 minutes. Do not press STOP -- it
ends the run with no result.

Three things went wrong on the way, all fixed:

- **Stopped early, then discarded.** The run stopped on wall-clock time since
  the button, but the result is judged on first-to-last sample. At exactly 30 s
  the span was just under, so a run that was "precise" was thrown away as too
  short. Stopping now waits for the samples to span `MIN_SECONDS`.
- **The session was keyed to a misread name.** It started as
  `gocstanton1hurstan`; the reader corrected it to `hurston` later, and samples
  were only taken while the name matched, so none were taken at all. Samples are
  now taken whatever the name reads, and the record is saved under the held name.
- **Misread positions restarted the run.** The ship was parked, and the planet
  frame `y` read 198343.348 to a fraction of a millimetre on every good frame.
  The OCR drops digits from `x` now and then (`1804`, `48690`, `171595` for about
  648,000), and a single reading more than 3 m away restarted the run. It now
  takes 3 readings in a row **at the same new spot** (`STRAYS_TO_RESTART`): a
  moved ship stays where it went, a misread lands somewhere different each time.

**De-sync.** One run showed the system position frozen for 30 s (`moved 0.000 m`
five times), then jumping 19.7 km as the game caught up. The restart that
followed was right, since the frozen readings are stale. Nothing handles it
beyond that; if it turns out to be common, drop the frozen readings and keep the
good data either side rather than restarting.

**Crusader (2026-10-05), from the floating platform.** `rotating`: period 18,300 s
(5.08 h), rate +/-0.23%, axis exactly the system `z`, centre 1.9 km off the
system plane, circle radius 5,368,792 m against 5,366,936 m from the planet
frame (0.035%). It stopped after 30 s and 14 samples: the platform moves at
about 1.8 km/s against Hurston's 0.5 km/s, so the arc outgrows the 0.1 m
position resolution much sooner. That arc was only 0.6 deg, so the circle is
fitted from a short stretch and the centre is looser than Hurston's (26 m); a
2-minute run would tighten it. The axis is exactly `z` because every sample had
the same `z` height, not because of a fallback. 5.08 h agrees with the Z48 saves
(about 5.1 h) and replaces the 4.75 h from one 28 s pair, which was 7% short.
A gas giant needs no special handling: the run uses only the ship's planet-frame
and system positions, never the ground.

**ArcCorp (2026-10-05).** `rotating`: period 11,165 s (3.10 h), rate +/-0.96%,
axis exactly the system `z`, centre 218 m off the plane, circle radius 755,334 m
against 755,410 m from the planet frame (0.01%). 21 samples over 69 s, no
restarts. Stored so far: Hurston 2.49 h, Crusader 5.08 h, ArcCorp 3.10 h.

**microTech (2026-10-06).** `rotating`: period 14,847 s (4.12 h), rate +/-0.18%,
axis exactly the system `z`, centre 4 m off the plane, circle radius 680,230 m
against 680,225 m from the planet frame (0.0006%). 10 samples over 85 s, arc
2.06 deg, no restarts. The `Check` line did not fire, so counter-clockwise about
`+z` holds for a fourth body. Stanton is complete: Hurston 2.49 h, Crusader
5.08 h, ArcCorp 3.10 h, microTech 4.12 h.

The system position repeated (`moved 0.000 m`) six times in the run, for 6 to
13 s each, which cost samples (10 instead of about 14). Under `FreezeWatch`'s
20 s threshold, so nothing was logged about them. Looks like the Root row
refreshing in bursts, not a stuck capture, but that is not confirmed. Still
fitted cleanly. Sunset at the site was not compared with the sky.

**A frozen system position (ArcCorp, first attempt).** The position stopped
changing 9 s after ANALYSE and read `moved 0.000 m` for over 5 minutes; the run
hit its 5-minute limit and saved nothing. It was not called `static` because the
two readings before the freeze still moved. A retry minutes later was clean. The
player saw the number at the top of the screen change throughout. What the log
shows:

- No `fix lost`, `fix rejected`, planet-name garbling or contrast switching for
  the whole freeze. Elsewhere the OCR does one of these every few seconds, so
  perfectly clean, identical reads suggest the same pixels were read each time.
- Two freezes in this session (Hurston 30 s, ArcCorp 5+ min) began within 9 s of
  pressing ANALYSE, but three other presses did not freeze. Too few to call a
  pattern; the overlay click taking focus from the game is one guess.
- Candidate causes: the `mss` grab returning a stale frame; the Root row not
  updating while other HUD rows do; the game throttling after a focus change.
  Not settled.

`FreezeWatch` now writes one log line when the system position repeats for 20 s:
how many times the captured image changed meanwhile, and the Root row text the
reader saw. Image unchanged means a stale capture or a HUD that stopped drawing;
image changing means the row or the reader is stuck. It only logs; it does not
stop the run or warn on screen. Read it the next time a freeze happens.

**Clio (2026-10-06), a moon, and the false `moving`.** The system-frame path was
a clean circle of 336,962 m, which is Clio's 337 km at 0.15 deg latitude, so the
spin itself was measured. The planet-frame check gave 7,326,436 m for the same
circle, so the two disagreed and the run was called `moving`. The planet-frame
position was misread, and probably persistently: a parked ship's screen does not
change, so neither does a misread digit, which is why 16 samples within 3 m of
each other still carried it. The log showed the reader struggling throughout
(contrast cut flipping about 15 times, garbled planet name, `heights dropped`
with a 47,000 km height). The cause of the misread itself is not established.
Fix: a frame is no longer sampled while the HUD's own heights contradict the
position (`heights_conflict`, the same identity `|CamPos| - Radius == elev + alt`
that already vetoes saves). Frames with unreadable heights still pass, since
nothing contradicts them. Not tested against the game. The bad record was
removed from `bodies.json`.

**Clio re-run (2026-10-06, 17:41).** `rotating`: period 11,678 s (3.24 h), rate
+/-0.085%, axis exactly `z`, centre 5.9 km off the plane, circle radius 336,626 m
against 337,006 m from the planet frame (0.11%), 18 samples over 30 s. About
181 m/s at the equator, matching the 182 m/s drift in the earlier bad run's log,
so that run's system-frame circle was right and only its planet-frame check was
wrong. Labelled `moon` from the drop-down: the click works in game. It took four
minutes with three restarts while the ship was parked, with garbled planet-frame
positions (`pos=(288.0, 7856.0, ...)`, digits missing) and `fix rejected` lines.
Whether the heights gate helped cannot be told: the log prints only the first
`heights dropped` of a session.

**Likely cause of the misreads: light behind the `CamPos` row.** A bright cockpit
lamp sat behind the row at this spot. That is the bright-background failure
above, and it fits every symptom here: the same wrong position repeating on a
parked ship, `planet row unread`, the contrast cut flipping between values, and
the ruined first Clio run. Not proven, since the light was only noticed
afterwards and no second run was made with it removed. The analysis messages now
say `hold still, look at a dark area`. Open: three agreeing off-spot readings
count as "the ship moved", so a misread that repeats on an unchanged screen
restarts the run with the ship parked.

**Stalls in the system position.** On microTech, a second run read the system
position only every one to two minutes (jumps of 40 km, which is correct: about
290 m/s at 47 deg latitude). `FreezeWatch` stayed silent because it ignored
frames where the position did not parse. It now counts those, and its line says
how many frames were unparsed and what the Root row text looked like. Cause of
the stall still unknown; a bright background is the suspect.

### Places with no ground (2026-10-06)

ANALYSE works anywhere. With no body zone, or more than `space_line_m` (100 km)
above the body, it samples only the system position for about 60 s and stores a
**place**, not a body: `fixed` if most readings sit within 1 m of their median
(one wild frame does not count), otherwise `moving` with a speed and direction.
Park or dock first: a drifting ship reads as moving.

- Stored in `bodies.json` under `space <x>,<y>,<z> km` with `scope: "space"` and
  the median position. A run within 20 km of a stored place replaces it.
- The measurement cannot tell a jump point from a mining base from a Lagrange
  station: all sit still. That is what the **label** is for (planet, moon,
  orbital station, Lagrange station, jump point, mining base, PIO, other),
  chosen from a drop-down in the analysis block and written straight into the
  record. It survives re-analysis. It also works on planet records.
- Whether stations move in the system frame is not known yet; the first runs
  will say.
- Side effect: a point more than 100 km up near a body is space now. One test
  fixture used Everus Harbor (150 km up) as a landing site; it now raises
  `space_line_m` for itself.
- The game's `Current player location` text names a place but not its kind, and
  garbles; it is not used to classify.
- Not done: Lagrange points could be recognised from geometry (the star is at
  the origin and four bodies' centres are stored), and moon versus planet from
  a name table.

### The panel

The status line is at the top with a hairline under it; save and edit messages
replace it briefly, and the analysis progress goes into the analysis block, which
sits under that hairline and grows the window. The waypoint list and buttons stay
visible. After a run the block shows KEEP / DISCARD (the result is already saved;
KEEP only closes the block). The target block, with a compass arrow, shows only
while a target is set. The name field appears only for RENAME. SAVE auto-names.
Buttons are in two rows under the list, split by what they act on: waypoints
(SAVE, TARGET, RENAME, DELETE), then below a hairline the body (ANALYSE, REPORT)
on the left and the window (CLOSE, QUIT) on the right. The rename field opens
above the waypoint row.
The arrow is the same turn figure as the text, so it inherits the `HDG` problem
below: course over ground, not facing.

### The spin drifts, and is kept current (2026-10-14)

An analysis measures the rate over half a minute (Crusader's: 30.6 s), and a
small error in it adds up. Nine days on, parked at CRU-L4, the system-frame
position and the planet-frame fix agreed on the distance from Crusader's centre
to 1.5 km in 19.1 Gm and on the height to 1.9 km -- but the record put the
planet frame 51.5 deg off, the same on every line. That is a 0.33% rate error
over 9.2 days, and it put the star map's cross 16.6 Gm from the ship and the
sun times some 44 minutes out. The planet view's globe was turned wrong too.

So every frame that holds both positions re-checks the anchor
(`spin.measured_subsolar`, `State._recheck_spin`):

- a frame counts only when the two agree on distance from the centre and
  height along the axis (within 10 km, or 1e-6 of the distance) -- the two
  things the spin cannot change. A Root row frozen by a jump, or a misread,
  is off by far more. Not while the heights contradict the fix, nor from a
  fix that jumped: a dropped minus sign mirrors it at the same distance and
  height
- three frames in a row must put the star within 0.1 deg of each other
- the record is re-anchored and saved to `bodies.json` when it was 0.1 deg
  or more out, and its rate corrected from the old anchor when that is an hour
  or more back and the change is under 1%

First run, approaching Seraphim the same evening: `record -51.599 deg out`,
19 minutes after 51.51 was measured at CRU-L4 -- the extra 0.09 deg is the old
rate error over those 19 minutes, so the two measurements agree. The rate went
0.019672652 -> 0.019607844 deg/s: a day of **18,360.0 s, exactly 5.1 h**,
against the analysis's 5.083 h. A round number, so very likely the game's own.
It saved once and not again. microTech, 17 minutes later: `+11.075 deg out`
after eight days, a day of 4.1200 h against 4.1227 h -- round again.

**Not near the axis (2026-10-16).** The anchor is an angle around the spin
axis, and the centre is only known to some hundreds of metres (Nyx I's fit:
370 m). Close to a pole that is a large angle: 0.49 km from Nyx I's axis a
frame re-anchored the record by -42.8 deg. Frames within 1,000 km of the axis
(`SPIN_MIN_AXIS_M`) no longer count; at that distance 370 m is 0.02 deg.

## Height map (survey mode, 2026-10-14)

`ElevationUnderCam` is the ground's height over the reference sphere under
the camera, in flight as well as on foot, so the ground can be mapped without
landing. The ground under a sample is at radius + elevation from the centre.

**Grid.** A cube-sphere, equal-angle: the six faces of a cube pushed out
onto the body, each cut into n x n cells with n = round(pi/2 * r / 100 m).
A lat/lon grid was the alternative and squeezes its cells to nothing at the
poles. Equal-angle cells are 100 m at the middle of a face and 70.7 m along
its edges, on every body (measured: Hurston, Euterpe, Crusader). A body's n
is stored with its cells and fixed by the first sample, so a later radius
correction cannot shift cells already measured.

**What is recorded.** One sample per frame, only when the height came from
that frame and passed the identity check. The overlay holds the last good
height for `HEIGHT_HOLD_SECONDS`; recording the held value would copy it onto
ground flown over since. Nothing above the space line and nothing on a body
outside `BODY_RADII`. Cells keep a running mean and a sample count.

**Size.** Whole bodies at 100 m are out of reach -- Hurston is 1.26 billion
cells -- but only measured cells are stored. Saved compact (no indent: an
indented cell takes four lines), every 2 minutes during a survey and when it
stops.

**Gaps.** Cells are at most 100 m across, so samples 100 m apart skip some.
A gap-free strip needs samples under ~70 m apart. The map shows the gaps grey
rather than filling them: grey means unmeasured, and nothing else.

**First survey (microTech, around New Babbage, 2026-10-14).** 192 cells over
~50 km at ~200 m/s, so samples ~200 m apart: a dotted line on the map.
Heights -40 m to 1,488 m. No building-like spikes: every bump was 2-3 cells
wide and rose and fell over several samples, as terrain does.

**The ice sea between the city and the spaceport reads exactly -40.0 m**, for
~30 samples over ~12 km (confirmed by eye in game). Ground never holds a
height to the decimetre like that, so a run of identical heights marks a
water or ice surface. That is the lead for mapping shore lines.

**Second pass, over the city (2026-10-14).** 133 more cells: down from the
spaceport side (490 m), across the sea at -40.0 m again, then a loop on the
city side (22-155 m). There, neighbouring cells ~200 m apart never differ by
more than ~25 m, where New Babbage's towers would put jumps of 100 m or more
into a track that crossed them. So the HUD's ground looks like terrain, not
buildings. Confirmed: the loop was flown ~100 m over the rooftops.

**And directly, parked on a New Babbage roof (screenshot, 2026-10-14).** The
ship's radar altimeter (R-ALT, cockpit HUD) read 49 m to the roof, while the
debug HUD read `ElevationUnderCam: 21.437500 Altitude 1163.359750` -- the
roof stands ~1,114 m over what the HUD calls ground. Structures do not exist
for ElevationUnderCam, the whole city included: the height map shows the
terrain under a city, not the city. The debug HUD carries no radar altitude;
R-ALT is only on the ship's own HUD.

The same block has `XYPos: 701111.269927 563288.135477 Page: 4 (+Z)`: the
game's terrain seems to be paged by cube face too, with XYPos a position on
the face. Not used.

**A dropped minus sign gets past every check.** One sample landed at
longitude 140.3 instead of 39.7: x had lost its sign, which mirrors the fix
across the body at the same distance from the centre, so the radius gate and
the height identity both pass. Survey samples are now dropped when the fix
moved faster than `SURVEY_MAX_SPEED` (3 km/s) since the previous one.

**A sample about every 2 s, not every 1 s.** The city pass was flown at
~100 m/s and its samples came out 180-270 m apart (median 230 m), so a
recorded sample lands every ~2.3 s although `interval` is 1 s. Frames that
need the contrast ladder, or fail it, cost the difference. A gap-free strip
therefore needs ~30 m/s, not the 70 m/s first assumed.

**ElevationUnderCam high up (microTech, 2026-10-14, by eye).** It stays on
the HUD out of the atmosphere. A first report had it reading -40 there; that
was flying up and down over the ice sea, which is at -40 -- so it was the
ground, not a fallback. Corrected after the logged climb below. Near ~10 km
it seemed to change at random. A wrong value there would still satisfy the
height identity, since Altitude is derived from it, so survey samples are cut
off by height: `survey_max_height_m`, 5 km over the reference sphere,
measured from the position.

**The logged climb (microTech, 2026-10-14, 10:00-10:09).** Straight up from
ground at 108 m to 25 km, at ~50-80 m/s, with SURVEY on and every frame
logged (`survey h ... elev ... alt ...`). Every ElevationUnderCam that was
read, at any height, was the ground under the ship: 105-111 m, drifting a
little as the ship did, and passing the identity. No -40 and no random
values were read anywhere up to 25 km. What changes with height is whether
it reads at all, while Altitude on the same row keeps reading:

| height | frames | elevation read |
|---|---|---|
| 0-5 km | 59 | 83% |
| 5-7 km | 26 | 65% |
| 7-15 km | 98 | **0%** |
| 15-20 km | 53 | 36% |
| 20-25 km | 64 | 9% |

Between 7 and 15 km not one frame read -- the band where the "random number
changes" were seen by eye. Whether the HUD prints something unparseable there
or the OCR loses the value against the sky is not known: the raw row is not
logged. Either way nothing bad gets in -- what is read is right, and what is
not is dropped -- so the 5 km ceiling stays for a practical reason: below it
four frames in five give a sample.

Three frames in the climb failed the identity (two positions misread to
4,319 km and 51,691 km, one altitude to 59 km) and were dropped. The good
frame after the 4,319 km one was dropped as a jump, as designed.

**Speed test (Harper's Point, microTech, 2026-10-14, 10:24-10:30).** Three
legs at different speeds, ~2 km over the sphere. Spacing worked out from the
log times and the cells added, in order:

| leg | speed | a frame every | kept | a sample every | a new cell every |
|---|---|---|---|---|---|
| slow | 33 m/s | 2.1 s | 76% | 92 m | 135 m |
| medium | 107 m/s | 2.1 s | 50% | 450 m | 470 m |
| fast | 180 m/s | 1.5 s | 74% | 365 m | 370 m |

33 m/s still left gaps: a line crossing 70-100 m cells at an angle needs
samples closer than 92 m. The medium leg's 50% kept is more likely the light
than the speed.

**Low and slow (microTech, 2026-10-14, 10:41-10:43).** Flown at just under
20 m/s by the ship's indicator, ~650-820 m over ground. 1,738 m first to last
new cell in 98 s = 17.7 m/s, agreeing with the ship. 61 frames, one every
1.65 s; 52 kept (85%), so a sample every ~34 m. Cells there are ~75 m, and
18 of 22 steps between new cells went to the neighbouring cell: an almost
unbroken line. Five frames failed the identity (Altitude misread, e.g.
6,337 for 634) and two were dropped as jumps, each right after a misread.

Working the speed out from the cells needs care: matching log lines to new
cells in order runs out of cells early when most cells take two samples, and
that first gave 25 m/s here. Measure first to last over the whole survey.

Of 206 frames, 14 were dropped as jumps, and several of those followed
frames whose heights were unread. Such a frame still sets the position, with
nothing to check it, and the jump test measured from it -- so one misread
there cost the good frame after it. The test now measures from the last
position the heights backed (`checked_pos`).

So -40 is not a fallback value: it is the ice sea's level on microTech, and
a run of exactly -40.0 there is water. Other bodies' seas may sit at other
levels.

**Drawing (tkinter).** The globe was first all 24 x 24 tiles a face, grey
where unmeasured: 1,728 canvas polygons a frame for 3 measured tiles, 154 ms
a redraw while dragging, and the grid of squares did not read as a ball. Now
the body is one shaded ball (140 steps, about one colour shade apart, so no
rings when zoomed in) with only the measured tiles on it, 192 a face (8 km
on microTech), each the mean of the measured cells inside it -- each cell
counted once, so standing still does not outweigh ground flown over. Tile
corners are matched by position, so neighbouring tiles rise together across
a cube edge too and the mesh does not tear. 10-35 ms a redraw. The cost now
grows with the area surveyed, one polygon a tile in view. The height ramp's
low end is purple, not blue: blue vanished against the globe.

The Height map tab paints measured cells into a `PhotoImage` on a gnomonic
map around you; ~190 ms for 10,000 cells in view. Meridians are straight on
that map and parallels nearly so; the LAT/LON grid samples both, at a round
step chosen so lines are ~120 px apart (`map_grid`). It opens on the busiest
survey area (`centre_of`: the 50 km tile with most cells). The middle of all
the cells was the first choice and landed on empty ground between New
Babbage and Harper's Point, ~1,500 km apart -- further than the map shows
even zoomed out (~650 km).

**Display options (Height map tab, 2026-10-15).** Three switches, drawn
bottom to top: *Filled relief*, *Survey samples* (the coloured squares),
*Height lines*. Relief is on by default, with the lines; samples are off, since
they hide the relief. The relief is `height_grid` on a finer grid (50 m, or 4 px
when zoomed out) that reaches only 400 m from a measured cell, so it fills the
gaps between survey legs and stops at the edge of the survey. Hillshade is from
the upper left with slopes drawn twice as steep. The grid is kept like the
contours (`relief_grid`, until the survey or zoom changes or you pan off it)
and redrawn in 4 px blocks.

**Drag and zoom speed (2026-10-15).** A full redraw with the 6 km square in
view cost 0.35 s at 12.5 m a pixel, and every mouse-move event drew once, so
the events queued up and the map lagged behind the hand. Now: drag and wheel
events are folded into one *rough* draw per idle moment (0.08 s: kept contours
and relief used at whatever zoom they were made for, relief in 8 px blocks),
and the full draw follows 250 ms after the last event. The relief is worked
out one pixel to a block and blown up by Tk (`image copy -zoom`); putting
every pixel cost more than working the colours out. A settled redraw is
0.15 s; the one after a zoom is 0.5-0.7 s at 25 and 12.5 m a pixel, the two
height grids being worked out again.

**numpy (2026-10-15).** Profiled on microTech's 1,403 cells, Tk itself was
cheap (16 ms to put and zoom the relief image, 13 ms a globe redraw); the
time went on per-point Python loops: `height_grid` 290 ms, marching squares
170 ms, `relief_grid` 160 ms, `relief_spans` 65 ms at 12.5 m a pixel. Moving
those onto numpy took the full draw there from ~550 ms to ~77 ms, with the
same heights (within 1e-13), shading and contour lines. The relief is now an
RGB array handed to Tk through Pillow, coloured on a smooth scale rather than
the 101 steps the string version cached. Not faster: a 10 m contour interval
(~230 levels in view) still costs ~0.4 s, each level a pass over the grid;
the real interval is a twentieth of the body's range, so a handful of levels.
The fill is a guess between legs 200-300 m apart, not measured ground; the
samples switch shows what was measured.

**Drag step (2026-10-17).** Reported slow after railways were added; the
railways cost ~1 ms a draw, so not them. A drag step was ~100 ms, of which
the legend (160 canvas lines redrawn every step) took ~17 ms and
`local_cells` (cell centres worked out in Python, twice a draw) ~20 ms.
The legend's bar is the whole ramp whatever the range, so it is now drawn
only when it appears or goes flat, and its labels updated; cell centres are
kept per body (`cell_centres`, redone when the cell count changes) and
`local_cells` is numpy. Drag step ~70 ms, same cells to 1e-10 m. Only new
cells' centres are worked out (cells are only added, at the end of the
dict): redoing all of them took 0.7-0.8 s at 92,000 cells, one new cell now
5 ms. Scaling plan in TODO.md. What is
left: Tk's own redisplay ~30 ms, putting the relief image ~22 ms, LAT/LON
grid ~17 ms, contours ~13 ms.

**Survey waypoints.** A survey saves `survey-NNN` (type `survey`, so a
rename keeps it one) where it first records the ground on a body,
unless a survey waypoint is already within 5 km. Checked in game
(2026-10-14): a restart 2.6-3.1 km from survey-001 added none, one 19 km
away added survey-002.

**Waypoint types (2026-10-15).** Every waypoint has a `type`: `poi` (saved
by hand) or `survey` (a survey's start marker). It replaces the old
`"survey": true` flag; `load_waypoints` fills in a missing type and turns the
flag into one, so older files convert themselves. Survey markers crowded the
star map, so each view has its own default: star map POI only, height map
survey only, waypoint table both. SHOW ON MAP ticks the type of the waypoint
it shows, or the map would open on nothing. An older exe keeps the field on
save, since a waypoint is saved as the dict it was loaded as.

## Traced lines: railways (2026-10-17)

**Map symbols.** `examples/topomapsymbols.pdf` (USGS, "Topographic Map
Symbols") is the reference for how features are drawn on the height map.
`examples/` is kept local, not published. Railways use "Standard gauge
railroad, multiple track" (page 3): two parallel lines with ticks across.

**Survey modes.** A height survey records ElevationUnderCam into cells; a
trace records only where you went, as a line. `traces.py` holds the logic
(no Tk); `traces.json` is a list of `{"name", "kind", "planet", "started",
"points": [[x, y, z], ...]}` in the planet frame. Started from the SURVEY
menu (`trace a railway`), stopped with END TRACE. Only `railway` exists so
far; `kind` is there for shore lines next (see TODO.md).

**What a trace keeps.** The HUD's heights are not used: on foot they are
often not shown, and on the metro they contradicted good positions (below).
Each fix is judged against the last point kept instead. Dropped: a height
over the centre that changed faster than TRACE_MAX_CLIMB (100 m/s), a move
faster than SURVEY_MAX_SPEED (a dropped minus sign keeps the height), a fix
on another body, and one within 25 m of the last point (hovering). A
one-point trace is dropped on stop.

**First ride, New Babbage metro (2026-10-17).** railway-001: 54 points over
42 km, a fix every ~2 s at up to ~400 m/s, so points 700-900 m apart. The
first gate (drop when the heights contradict the position) dropped 45 of 107
fixes, though the positions logged in those stretches were continuous and
changed height at ~20 m/s; a 45 s stretch was lost and joined by a 5.6 km
straight line. The common misread, 0 read as 6 in x (520,018 -> 526,217),
moves the fix ~6 km and ~3.5 km up at New Babbage, so the height jump
catches it; replayed on the earlier flight it dropped all 9 and kept the
route. Weak spots: a misread digit in a coordinate near 0 barely changes the
height, and after a long gap the allowance grows (100 m per second of gap).
The first point has nothing to be judged against.

**Drawing.** A wide black line with a thin light one down its middle gives
the two rails with clean joins on curves; ticks every 40 px, 6 px either
side, drawn on top so they cross both rails.

## ElevationUnderCam over a liquid lake (microTech, 2026-10-17)

A free-fly survey of a small lake (~500 x 900 m), started skimming the water
in a small ship, with every frame logged. The ship held 1,231-1,251 m over
the reference sphere throughout; 392 frames had both heights read:

- 297: **elev - alt = ship's height**, to under 1 m. The HUD's "ground" was
  *above* the ship, by 0-73 m, and Altitude was the distance up to it.
  This "ground" is neither the water surface (not flat: 1,235-1,309 m) nor
  the bed (it cannot be above the ship). It rises smoothly to the west like
  terrain: most likely the planet's ground as if the lake were not there.
- 49: the usual elev + alt = height, ground 1,224-1,246 m, 0-18 m below the
  ship: mostly the south and south-east, where a settlement's piers stand
  in the water and the ship flew a little higher. Survey mode kept these.
- 52: neither, misreads.

The sweep went round the shore and zig-zagged across the middle. The
middle looked empty on a first plot only because positions are logged
every ~6 s and survey lines every ~2 s; placed by time between logged
positions, 395 of 429 frames land on the track. From 19:32 to 19:38 the
reader kept losing the HUD (debug HUD not on screen, CamPos row unread,
`-687,287` read as `87,254`), down to ~10 frames a minute from ~30: most
likely bright water or sky behind the HUD text, as before.

So over a lake the HUD gives no depth and no surface. The water level has
to come from the ship's own height while skimming (~1,232 m here). Survey
mode was right to drop the 297: they fail its identity. A frame where the
HUD's ground is above the ship (elev - alt = height) is a sign of water --
or of anything else cut below the planet's ground -- but where that ground
dips below the water it reads as normal, so it cannot mark the whole lake.
The ice sea near New Babbage (exactly -40.0 m, passing the normal identity)
behaves differently: a sea level, not a carved lake.

**Lake survey (built 2026-10-17).** A trace of kind `lake` (SURVEY > survey
a lake). Its first fix sets `level`: the camera's height over the reference
sphere less `water_below_cam_m` (2 m), as the pilot starts skimming the
water; a height over the sphere, so the surface curves with the body. The
water is the fan of triangles from the first point to each step of the
route (`traces.fan`): "everything between the start and the route flown".
Filling the outline instead would go wrong twice over: PIL fills polygons
even-odd (a pentagram's middle comes out empty), so a route crossing itself
or flown round one and a half times leaves holes. The fan's limit: the start
must see the shore across water, or a headland it cannot see past is
covered. On the height map all lakes are painted into one mask (overlaps
merge), drawn as an RGBA image over relief and contours with the LAT/LON
grid raised back over it; the shore is the mask's edge, 2 px, found by
erosion padded with the edge's own pixels (PIL's FIND_EDGES drew a shore
along the map's edge where a lake ran off it). Cells inside a lake are left
out of contours, relief and the colour range; the contour cache key holds
the lakes' point count. Replayed with the sweep above (169 logged
positions): the lake comes out as flown, a drag step 25 ms with it, 21 ms
without. Not yet surveyed in game with the new mode. That replay was then
added to `traces.json` as `lake-001` (169 logged positions, level 1,229.9 m)
so the lake shows until it is surveyed with the new mode.

**First lake survey in game (`lake-002`, 2026-10-18).** 85 points, level
1,232.0 m (lake-001's replay: 1,229.9 m); about 98% of lake-001's water is
inside it. Skimmed at ~5 m/s, at most 51 m/s. One misread got through: z
129,051 read as 129,668, 617 m off the north shore in 4 s (154 m/s) but only
78 m higher, under both TRACE_MAX_CLIMB and the 3,000 m/s limit. It drew a
~29,000 m2 wedge of false water and was removed by hand (backup in bak/).
Since then the speed limit is per kind, `TRACE_MAX_SPEED`: railways keep
3,000 m/s (railway-001 was flown at ~350, up to 650), lakes 100 m/s. A
replay of lake-002 drops only that point. A sea, too big to skim at under
100 m/s, will need its own kind with its own limit.

**Sea survey (built 2026-10-18).** A trace of kind `sea` (SURVEY > survey a
sea), for water too big to skim at under 100 m/s. Asked, the user chose a
lake in all but speed: any sea, not one place; the level from the first fix
(not the HUD's heights, nor a fixed value); the water still the fan from the
first point, accepting that over a big sea a headland the start cannot see
past is covered; and `TRACE_MAX_SPEED` 1,000 m/s, with no other guard. So a
misread like lake-002's (617 m in 4 s) gets through on a sea; only one over
1,000 m/s or `TRACE_MAX_CLIMB` is dropped. `traces.WATER` ("lake", "sea")
marks the kinds with a level and a fan; the overlay says SEA / END SEA, and
the height map draws seas as lakes under one switch, "Lakes and seas".
`STEP_M` (25 m) is left alone: flown fast, points are spaced by how often
the HUD is read (a fix every ~2-6 s, so ~600 m+ at 300 m/s), not by it.
First flown 2026-10-18 (`sea-001`, microTech, 13 minutes) and lost: the
first fix had y read with a minus sign (-429,205.7 for 429,205.7), 858 km
off at the right height, so it passed the climb check. Every fix after it
was judged against it and dropped as a position jump (858 km needs 858 s
at 1,000 m/s; the flight took 800 s), and END left one point: "too short".
Every point after the first is checked against the one before it, but the
first was checked against nothing. Since then `trace_fix` holds the first
fix (`State.trace_held`) until the next one agrees with it (`trace_jump`:
climb and speed), and replaces it with that one if not; a lake's level is
set only then, so the overlay keeps saying "skim the water" until it is.
Replaying sea-001's 110 logged positions (one every ~6 s) keeps 93 of
them, level 407.7 m, a sea about 31 x 29 km.

**Waterway survey (built 2026-10-18).** A trace of kind `waterway` (SURVEY >
survey a waterway) for rivers and canals: start at one end, fly along the
middle, END TRACE at the other. No level and no fan: a line, painted into
the lakes' water mask with PIL `line(joint="curve")`, so it joins a lake it
runs into and gets the same shore edge. Width chosen with the user: real
metres, to scale, never under 2 px. Each waterway stores `width_m`, copied
from `waterway_width_m` (default 30 m) when it starts, so the default can be
tuned and one waterway corrected in `traces.json` without moving the
others. At 30 m it is 5 px at 6.25 m a pixel, nearly all shore colour,
and 2 px from 15 m a pixel out. `TRACE_MAX_SPEED` 200 m/s. Heights under a
waterway are not left out of the relief as a lake's are: at 30 m it is
narrower than a 100 m cell. The height map switch is now "Lakes, seas,
rivers". Not yet flown in game.

**Building survey (built 2026-10-25).** A trace of kind `building`, walked
round on foot in first person, a point every 1 m (`BUILDING_STEP_M`),
`TRACE_MAX_SPEED` 20 m/s. building-001 (Wala, ArcCorp Mining Area 061):
64 points in 1 min 46 s, ~146 m round, points ~2 m apart at walking pace
(a fix every 1.3-1.7 s), so corners are cut 1-2 m. Positions came from the
`Zone: wala Pos:` row (0.1 m) as `CamPos` is often missing on foot. Long
walls straight to ±0.5 m, the east wall ±0.15 m. Three fixes dropped as
jumps, none at a corner. Ground under it varied 1.8 m: irrelevant, these
stand on legs.

`traces.square` squares the walk at draw time, from the raw points: the
walls' direction is the length-weighted mean of the step angles modulo
90 deg (4 theta on the circle); steps are split by the axis they mostly run
along into walls standing at their weighted mean; the shortest wall under
`BUILDING_MIN_M` (2 m) is dropped and its neighbours joined, until none
is; walls are pulled in `offset_m` (inside = left of travel if the walk is
anticlockwise); corners are where walls meet. Corners come from walls
meeting, so the cut corners do not matter. building-001 gives 12 corners at
19.2 deg, 730 m2, matching the in-game map (main block 11 x 41 m, wings
10 x 10 and 10 x 16 m, stairs as a 2.7 m notch). The user confirmed about a
metre is all that is wanted, and that the in-game map's outlines are
walkable areas, not walls. A ±0.4 m wobble on a synthetic walk moves
corners up to ~0.7 m.

The height map's closest zoom went from 6.25 to 0.39 m a pixel (a 40 m
building is ~100 px there). The new Buildings switch pushed the legend text
off the bottom of a 760 px window, so it lost three lines: "tan: building"
(the switch says it), and two shortened.

**building-004 went haywire (2026-10-25).** On foot `CamPos` is never read
(all four walks are 0.1 m km-row values), and the km row's x misread one
digit: `-21.1274km` as `-21.1974` for 16 s (8 points, 70 m off) and as
`-21.1174` on other frames (10 m). The jump check allowed 20 m/s times the
seconds since the last *kept* point; standing 5 s at the start made that
100 m, so the 77 m misread was kept, became the reference, and the right
fixes after it were dropped as jumps while later misreads that agreed with
it were kept. Now: `TRACE_MAX_SPEED["building"]` 8 m/s, and
`TRACE_MAX_GAP["building"]` 4 s caps the seconds it is judged over (32 m
at most). Five drops in a row (`TRACE_LOST_DROPS`) put LOST TRACK in the
overlay's middle lines in TURN_COLOUR, and a CANCEL button (survey block,
tracing only, as the button rows are full) throws the trace away. 10 m
flips still pass: they are within walking range. The real fix is reading
`CamPos` on foot. building-004 was deleted from `traces.json`. The SURVEY
button went from 10 to 12 characters: "END BUILDING" had been clipped.

**Building names (2026-10-25).** A building can carry a `label`, a name for
what it is that need not be unique (the user: "Mining Control" is found at
every mining area); `name` (building-001) stays the unique id. END BUILDING
opens a name row in the overlay (as EDIT's, taking focus while it is open):
an Entry plus a ▼ button popping a tk.Menu of `building_labels` (names
given so far), not a ttk.Combobox, as the overlay uses plain tk throughout.
An empty name, X, Escape or closing the panel leaves it unnamed. Checked by
driving the overlay from a script (right-click the pin, press END BUILDING,
type, Enter); the ▼ list was not, as tk_popup blocks until dismissed.

On the height map names were first printed on every building from 0.78 m a
pixel in, on a tan patch, biggest first and skipping overlaps; the user
found them too big, burying the map. Now a name is printed only where its
box fits inside the building's outline (`traces.inside_ring` on its four
corners), at any zoom; otherwise the outline gets `<Enter>`/`<Leave>` tag
bindings that show it by the pointer (canvas items tagged `name`).

Renaming on the height map: first a left click that did not drag; the user
then asked for a right-click menu instead, for buildings and waypoint pins
alike. `context_menu` looks under the pointer (`find_overlapping`, 2 px
round it) in `pin_items` (every drawn item of a pin -> waypoint id) and
`building_items` (outline -> trace name, label); a pin wins, as pins are
drawn over buildings; nothing under it, no menu. **Rename...** opens
`ask_name`: a ttk.Combobox (the main window is ttk throughout, unlike the
overlay) with the names given so far, OK / CLEAR / X, beside the pointer;
for a waypoint without CLEAR, as a waypoint needs a name, saved through
`rename_waypoint` by id (a name in use is fine). Checked in a test window: a
left click on a building opens nothing; right-click on a building, on a pin
and on empty ground gave Rename..., Rename... and no menu, and both renames
were saved.

**Walking on past the start (Pad 2, 2026-10-25).** building-004 "Pad 2 -
Wrong": one full lap (back within 0.7 m of the start at point 35 of 51),
then on up the west side and along the top. Joined back from the far
corner, the closing step cut a 28 m diagonal across the pad: 12 corners,
572 m2. `traces.lap_end` finds where a walk is back at its start (once
over `LAP_AWAY_M` 8 m away, the closest point of the first return within
`LAP_CLOSE_M` 4 m) and `square` cuts the walk there: 8 corners, 366 m2.
The raw walk is kept whole. The overlay's middle lines say BACK AT THE
START in TURN_COLOUR once `lap_end` finds the lap. The tighter jump check
did its job on this walk: 7 position misreads and a height misread dropped.

**Height map not updating (2026-10-25).** Reported after building surveys:
your + stopped moving and a waypoint just saved (Elevator, a Cargo
Elevator POI) did not show. The map only redraws when `look()` changes,
and it held your position only while the map follows you: after Go to,
SHOW ON HEIGHT MAP or a pin's Show on height map (`held`, kept until you
leave the body) nothing redrew, so the + froze. Waypoints were not in it
at all, so a new one waited for some other change. `look()` now also
holds where you are whenever you are on the body ([5]; [2] still alone
decides the centring), the body's waypoints, and each trace's name. The
Elevator itself was also hidden by the POI waypoints switch, off by
default. Not a crash: squaring every partial walk of all seven buildings
raised nothing. Checked in a test window with the real traces and
waypoints: following, the map moves under the +; held, the + moves 13 px
per 5 m at 0.39 m a pixel; a waypoint added standing still shows.

**Jumping to the height map (2026-10-17).** SHOW ON HEIGHT MAP in the
Waypoints tab, and a right-click menu on star map pins (Show on height map,
Show details), call `HeightMapTab.show_waypoint`: it opens the waypoint's
body, turns its type on and centres on it as Go to does, keeping the zoom.
Show details is `waypoint_text` (as Copy) plus the save time, in a window of
its own. The height map's legend text was cut off at the bottom by then
(two more switches, two more key lines) and was shortened to fit.

## Main window text and screen scale (2026-10-15)

The Windows scale of a second screen never reached the text. `mss` makes the
process per-monitor DPI aware when it loads (thread awareness 0 before, 2
after), so Windows stops enlarging the window, and Tk sizes point fonts once
at start-up from the main screen (`tk scaling` 1.667, 120 dpi, 125 %). An
iPad as a 150 % screen (144 dpi) got 125 % text, at any scale set for it.

The main window now has its own named fonts sized in pixels
(`points x dpi / 72`) from `GetDpiForWindow`, checked once a second and when
the window moves; on a change it resizes them, the table rows and the
column widths. Tk redraws every widget and canvas text using a named font
when it changes. Only the main window: the overlay shares the same Tk, and
one global `tk scaling` cannot serve two screens. Canvas drawings (pins,
lines) stay in pixels.

## System map default view (2026-10-15)

Zoom 1 used to put the farthest body 0.42 of the window from the star,
whatever the tilt, which wasted most of a 60-degree-tilted view. It is now
the closest zoom at which every waypoint shown, and every body that has one,
fits with its name (`starmap.fit_view`), worked out for the default angle so
turning the view does not change it. The star stays in the middle, as it is
what the map turns about. Stanton opened 1.6 times closer, Pyro 1.1.

## Sharing waypoints and reports (2026-10-17)

Both tables take several rows (Ctrl/Shift-click); right-click gives **Copy**
and **Export**, and an **IMPORT** button reads a file someone sent. Export
writes the selected records in the format of their own file
(`waypoints.json` is a list, `bodies.json` a dict by place), so an export
can be imported or dropped in as is.

Copy is meant for Discord. A waypoint is a few readable lines (name, type,
system and body, lat/lon, height, note), not coordinates: the user chose
readable over re-importable. A report goes in a ``` code block, because its
lines are column-aligned and Discord's proportional font breaks them.

What an import checks, and why:

- **Fields.** Everything a record is placed or drawn by is required, but not
  every record has every field: `radius` only in the planet frame, `elev` and
  `agl` only where the HUD agreed, `frame` missing on the oldest waypoints
  (all planet frame). Reports need different fields per kind (rotating,
  static or moving body; fixed or moving place), taken from what
  `spin.make_record` / `make_space_record` write and `report_lines` reads.
  Bad records are skipped and listed; the rest still import.
- **The date.** `saved` / `analysed` become the import time, and the note
  starts `Imported on : <date>`. A report's `t_ref` (the sun's phase anchor)
  is left alone: it is a measurement, not a date.
- **Waypoint clashes.** The same name, or within 1,000 m of one of yours.
  Distances only compare like with like: planet-frame waypoints on the same
  body (each body's coordinates are its own), system-frame ones in the same
  system. Yes on a name clash asks for a new name, as names are keys.
- **Report clashes.** A body has one report, so the same body offers only
  No / Replace. Places in space clash within 20 km, the app's own
  same-place distance (`SPACE_MATCH_M`): anything closer would compete with
  yours when you ANALYSE or open the report there. A place that turns with a
  body is compared by its position over that body, as `nearest_space` does;
  its system position is only where it was during the analysis.
- **Order.** Each accepted record is added before the next is checked, so
  records in one file are also checked against each other. A Replace is
  checked before anything is removed, so a refused one loses nothing. The
  file is saved once at the end.

Replacing a body report replaces what the sun times and the star map's
placing of that body come from.

## SUB and QT on waypoints (2026-10-18)

Two fields on every waypoint, backfilled on load like `system` and `type`:

- `sub`: what kind of place it is, one of `subtypes.SUBTYPES`, or `""` for
  not said (shown as `none`). It picks the icon on the star map pin and the
  height map spot. The list and the icons live together in `subtypes.py`;
  adding a kind is a name and an icon there, nothing else. An icon is shapes
  in a -1..1 box, drawn on a dark badge, so it reads over the globe and over
  the height map's colours alike. A `sub` with no icon (an imported one from
  a newer list, say) falls back to the plain pin.
- `qt`: whether you can quantum to it. Defaults by frame: `true` in deep
  space, where what gets marked is a station or a jump point, `false` on a
  body, where it is mostly your own spot. Applied to the 55 existing
  waypoints the same way, so the user sets `true` on cities and outposts by
  hand.

Routing (`qt_hop`): a QT-no target on a body is reached by jumping to the
nearest, over the ground, of the QT-yes waypoints on that body and its six
orbital markers. The OMs are always there, so there is always an answer, and
with no QT-yes waypoints on the body this is exactly the old `VIA OM-x`. The
VIA line now also gives the bearing from the hop to the target; from a polar
OM there is no compass bearing, so none is given. A QT-no target in deep
space hops via the nearest QT-yes deep-space waypoint in the same system,
direct; with none, no VIA line. A target in orbit still gets no VIA line.

The overlay's live DIST/BRG/turn and arrow still point at the target, not
the hop: the jump is flown with the game's own marker, and from where it
drops you the live guidance is the overland leg. The height map draws that
leg as a dashed magenta great circle from the hop (labelled `QT <name>`) to
the target; on its gnomonic projection a great circle is a straight line.

The save itself stays one click with no dialog, so the game keeps focus.
RENAME on the panel became EDIT: name, a SUB menu and a QT box, so both can
be set in game right after saving. `edit_waypoint` checks the SUB before the
rename, so a refused edit changes nothing.

The Waypoints tab has a name search (`search_waypoints`): part of the name,
any case, filtering as you type, on top of the system/body/type filters. It
matches the name only, as asked; not SUB or note. Picking a pin on a map
clears it along with the other filters if it would hide that waypoint.

## Flown legs in the relief (microTech, 2026-10-18)

The expanding square's legs show in the height map's colours and shading.
In a 12 x 12 km view (910 cells, most with one reading), each cell against
a sloping fit to its neighbours within 400 m: typically 11 m off, 5% more
than 54 m, and a cell's error matches its nearest neighbour's (correlation
0.51), so stretches of a leg read high or low together. The fill adds to
it: `height_grid` is inverse-distance weighted and passes through every
cell, so the ground comes out flattest on the track (median slope 0.19)
and steeper between legs (0.28-0.33). Tried in a scratch script, numpy
only: a Gaussian average (200 and 300 m) and a sloping (local plane) fit
(200-400 m). They soften the legs without removing them, blur real
detail, and the plane fit blows single bad cells up into dark pits.
Dropping cells over 30 m off their neighbours took 144 of 901, real ridge
included, leaving holes. The fill was left as it is. More readings per
cell are the fix: a second square, offset half a line spacing.

The closest height map zoom is now 6.25 m a pixel (grid 0.05 deg, ~870 m,
on microTech and Hurston). The survey pattern is drawn 3 px wide, 4 on the
current leg, dashes 10/6, for a small screen.

## OCR engine: tesserocr instead of pytesseract (2026-10-25)

pytesseract starts a `tesseract.exe` per read, which reloads the language data
each time. tesserocr runs the engine inside Python and keeps one engine per
thread. It releases the GIL while reading: the Tk thread's worst pause during
three full reads was 18 ms.

Measured on 20 frames of the real HUD near Crusader (788x403 crop, scale 2.0,
cut 28), alternating engines frame by frame:

| conditions | pytesseract | tesserocr |
|---|---|---|
| game in its menus | ~905 ms | ~780 ms |
| logged in, in flight | ~1100-1400 ms | ~900-1150 ms |

Both gave the same fix on 79 of 80 reads; the odd one out was pytesseract
reading Crusader's radius as 7,450,910.

Tried and not worth it:
- `OMP_THREAD_LIMIT` 1, 2 or 4: no difference beyond run-to-run noise.
- The fast English model: the UB Mannheim install already ships it (same file
  as `tessdata_fast`, md5 `d1be414f...`).
- Word lists off (`load_system_dawg`, `load_freq_dawg`): about 2%, noise.
- Scale 1.0: about 45% faster but 0-1 of 20 frames right -- digits swap
  (5/8, 0/9) into fixes that still look plausible. Scale 1.5 needs
  `contrast_radius` 4.5 (in proportion) to stay 20/20, and saves about 10%;
  left at 2.0 until it has been checked over more backgrounds.

## Reading only the wanted rows (2026-10-25)

Most of a read is recognising the ~31-35 HUD rows, of which the parsers use
about ten. `RowReader` learns the row layout from a full read, then on later
frames finds the lines without recognising them (75 ms) and, if they sit where
they did, recognises only the wanted rows. `read_rows_only: false` turns it off.

- Each read is checked against the fields (`hud_fields`) the full read it
  learned from yielded. Losing the fix or the radius redoes the frame in full.
  Losing anything else is kept -- full reads drop Zone-row fields now and then
  too, and the State settles them over frames -- but three such reads in a row
  relearn the rows. Without a check, the first layout, learned from a frame
  that read "Current player tocation", dropped the location for 24 frames.
  Redoing every short read in full cost ~2 s per frame and happened on 3 of 20
  live frames, which is what made the check this lenient.
- Rows may drift half a row height between layouts. They were seen moving up
  to 6 px of 22 as letters below the line came and went; a quarter height
  failed on that. A row added above moves the rest by 26 px.
- Rows are picked with the parsers' own misread-tolerant patterns, and every
  HUD marker row is kept (the synthetic test HUD has no CamDir row).
- Bands are cropped in PIL, not set with `SetRectangle`: a rectangle starting
  at x=0 and spanning the full width makes Tesseract 5.5.3 read the bottom of
  the image, whatever its top.
- A full read relearns the rows every 60 partial reads.

On the 20 saved frames run twice, with the Vulture frame (a different layout)
dropped in: 38 of 41 reads partial, 0.56x the time of full reads (630 against
1228 ms per read, game running). Fix, heights, system, location and HUD-visible
matched the full read on every read. The system position and the Root row
read *more* consistently: 717.5 every time, matching the SolarSystem row,
where the full read wavers between that and 747.5 or misses it.

Live at ArcCorp (20 frames, then replayed with the final rules): 19 of 20
partial, 0.55x the time. CamPos identical on every frame. Where the two
disagreed, the row read had the altitude right 7 times to the full read's 1;
it read the radius as 800000.9 three times (the State keeps the roundest) and
the location once with a stray "{LZ ..." tail (settled over frames).

## Waypoint ids: names can repeat (2026-10-25)

The user wanted many waypoints called Cave. Names had been the key: ~50
places found a waypoint by name, the Waypoints table used it as the Treeview
iid (a second "Cave" row raises TclError, which would also stop the main
window's once-a-second tick), and target, EDIT, DELETE, notes, SUB, QT, pins
and Go to all took the first match. Now each waypoint has `id` (12 hex from
uuid4, `new_id`), filled in by `backfill_ids` on load (also mending two that
share one) and saved once; the user's 65 got ids with nothing else changed.
`find_waypoint(wps, id)` is the one lookup; the edit functions take an id;
`state.target` is an id; overlay list rows lead with it; `starmap`'s point
lists are `(id, xyz)` and each map keeps `names` for labels; Go to's
Combobox shows names and maps its index to `goto_ids`. Uniqueness checks are
gone (empty names still refused). Import: a shared name is no clash, only
nearness (1 km) is; Replace takes the nearest by id; ids in a file are
dropped (`IMPORT_FIELDS`) and a new one given; the name-taken dialog and
`free_name` went. Export keeps `id`; older versions ignore it on import.
The CLI has only names, so `one_named` refuses a name several share, listing
where each is. Checked in test windows with two Caves: the overlay's TARGET,
EDIT and DELETE hit only the one selected; the table has a row each; Go to
reaches each; the star map pins each.

## One right-click menu per kind of thing (2026-10-25)

The menus had grown one by one: the star map's pin menu offered Show on
height map greyed out for a deep-space pin, bodies had none, the height map
only Rename, the tables only Copy/Export. Asked for a consistent way between
star map, planet view, height map, the waypoint data and the reports, the
`Navigator` (created in `open_main`, handed to every tab) holds the moves
between tabs and builds three menus -- waypoint, body, building -- used
wherever the thing is right-clicked: `here` names the tab, whose own entry
is left out; anything that does not apply is left out, not greyed. On the
star map a pin wins over a body under it, a moon or planet gets the body
menu, and in a body's own view the rest of the canvas is that body; the list
of unplaced bodies has the body menu too. On the height map a pin wins over
a building, and bare ground is the body. Waypoints and Reports put the menu
above Copy/Export (a place in space gets only those). Show details is one
`details_window`, placed by `place_near` (also used by `ask_name`); its text
comes from `waypoint_details_text`, `body_details_text` and
`building_details_text` with `traces.building_facts`, all testable.

**Edit... (2026-10-25).** The Waypoints tab had SUB, QT, a note and Shown
around below the table, easy to miss. They moved into one window,
`ask_waypoint`, opened by Edit... in the waypoint menu wherever a waypoint
is right-clicked (Rename... stays, for consistency). OK saves through
`update_waypoint`, which checks the name and SUB before changing anything.
Then the rest went too: the name field, RENAME, SHOW ON MAP and SHOW ON
HEIGHT MAP were in the menu already, DELETE became Delete... in it (asks
first, clears a target that was it), and IMPORT moved to a new Settings tab
(`SettingsTab`, Import waypoints...; `import_file` takes the tab's frame
as its dialogs' parent). Nothing is left under the Waypoints table. The
Reports tab keeps its own IMPORT at the top.

**SUB categories (2026-10-25).** Eight built-ins added (Settlement, FOB,
PAF, OLP, PAF Bunker, Ground Race Track, Crash Site, Derelict Ship), each
with an icon; "Forward Operating Base", not the "Outward" first asked for,
by the user's choice. The SUBs became a list the user manages, [name, icon]
pairs in `subtypes.json` (gitignored, sandboxed in the tests' harness):
`subtypes.use` puts it in place, `names()` / `icon_of()` read it, and the
pure `added` / `edited` / `removed` / `restored` change it (names unique
ignoring case). Icons are keyed by the built-in's own name, so a renamed
built-in keeps its drawing and a new SUB points at any of them.
`load_subtypes` falls back to the built-ins on a missing or malformed file;
`sync_subs` adds a SUB a waypoint carries but the list lacks (an import, a
hand edit) with no icon, so the Edit window never refuses a waypoint's own
SUB. `edit_sub` / `delete_sub` carry a rename or a clear onto the waypoints
and save both files. Settings has the list (name, icon, how many use it)
with Add / Edit / Delete / Restore built-ins; `ask_sub` previews the icon.
The overlay's SUB menu is refilled each time EDIT opens.

**A deadlock found on the way.** `ReportViewer.lines_for` (since the commit
that added report copy/export) held `state.lock` and, for the place you
were at, called `body_report`, which takes it again; `threading.Lock` is
not re-entrant. The Reports tab asks every tick, visible or not, so the
whole program froze once the report of the body you stood on was selected
with a fix. Show details for that body hit it at once (a test window froze
and had to be killed). Now `place_report_lines` lets go of the lock first;
a test runs it on a thread and fails, rather than hangs, if it comes back.
Test windows now use a watchdog thread: a Tk timer cannot fire while the
main thread is stuck.

## Deleting and restoring from the backups (2026-10-25)

Reports, waypoints and surveys can be deleted in the app, and put back
from the backups `save_json` keeps (BACKUP_KEEP = 30 versions of each
file). `backed_up(path)` reads them newest first with the time each was
replaced; the newest backup holding a thing is its last version, and that
time is when it went. What counts as "gone":

- a report: no report under its key, and no place in space within
  SPACE_MATCH_M (a place analysed again gets a slightly different key);
- a waypoint: its id is gone (ids are random, never given out twice);
- a trace: no trace with its name and start time (names are given out
  again once free; restored under the next free one if taken);
- a height map: its body has none (one surveyed again since is not
  offered).

Found by hand first: the user deleted Checkmate in testing and could not
tell which backup held it, as files are named by the time they were
replaced and places in space by their coordinates. Restore windows list by
name (a place in space takes its waypoint's name) with when it went.

Height surveys are not separable: cells keep a mean and a count, not which
survey measured them, so a body's height map is deleted whole. A cell
remembering its survey would allow more, for surveys flown after it.
`save_json(..., backup=False)` exists for report notes saved as you type;
everything else here saves with a backup, so a delete can be undone. The
height map's backups cover about an hour of surveying (saved every 2 min).

## Pop-ups open by the pointer (2026-10-25)

Found in review: Settings > Waypoints' Add... and Edit... (`ask_sub`) and
the import conflict window (`ask_conflict`) were never placed, so Windows
opened them at the top left of the screen; tkinter's messagebox centres on
the main window and is drawn in Windows' light colours. The rule now, asked
for as the default: every pop-up goes through `place_near`, which with no
point given uses the mouse pointer, just below and right of it, kept inside
the main window counting the pop-up's own title bar and border (taken from
the main window's: without them it ran off the bottom). The messageboxes
became `ask_yes_no` / `show_message` (`ask_buttons`): same arguments, the
program's colours, Enter for the first button, Escape or closing for
No. Only the Open / Save as file dialogs are still Windows' own and placed
by Windows.

## Height detail on the globe: investigated (2026-10-25)

Asked whether the star map's globe can show the height map's detail without
slowing it down. Nothing changed in the program; prototypes and numbers only
(1100 x 800 window; microTech's real survey, 2,312 cells, and a synthetic
32 x 32 km one, 102,400 cells, centred on it).

**Today.** The globe draws `coarse` tiles, 192 per face edge: ~8 km on a
1000 km body. The whole real survey is 24 tiles. Zoom 1 is ~5 km a pixel,
zoom 200 (the most) ~25 m, so zoomed in a tile is hundreds of pixels wide.
A drag step is ~30-45 ms, about the same with no survey at all: the shaded
ball (up to 140 ovals) and the grid cost as much as the tiles.

**Finer polygons do not scale.** Each tile drawn costs ~0.07-0.13 ms.

| tiles | real survey | 102,400 cells |
|---|---|---|
| 8 km (now) | 33 ms | 30 ms |
| 1 km | 50-65 ms | 90-155 ms |
| 100 m, all | 160-250 ms | ~10 s |
| sized to ~6 px, only those on screen | 40-160 ms | 2-3 s at zoom 100+ |

A screen full of surveyed ground is ~20,000 tiles of 6 px, whatever is done.

**Raw cells as one image** (each 2-3 px screen block mapped back to its cell,
in the coarse level whose tile is about a block): 20-100 ms a step whatever
the survey's size, and checked to hit the same cells as `cell_of` (2,000 of
2,000 random points). But at 100 m the real survey is dots: legs flown 500 m
apart, which the height map fills in.

**The height map's own relief as one image.** Zoomed in (view under ~200 km
half-width), `local_cells` + `relief_grid` worked out around the point under
the view's centre, kept while `covers` says the view is still on it; each
step maps the screen blocks onto that flat map and looks them up as
`relief_image` does, over the ball. It looks like the height map's filled
relief on the globe. Drag step 95-130 ms (2 px blocks; the image part 55-90
ms of it) on both surveys; rebuilding the relief on zooming or moving onto
new ground 3-35 ms for the real survey, 130-900 ms for 102,400 cells (the
same work as the height map's full redraw).

**So:** more detail is possible, not for free: about +50-90 ms a drag step as
prototyped. Ways to cut that, not yet measured: 3-4 px blocks (the image
part about halves at 3 px), working only over the screen box of the relief
rather than the whole canvas (the real survey covers a quarter of it at
zoom 200), and skipping the image when no surveyed ground is in view, so
other views cost nothing. Contours, lakes and railways could be projected
the same way as lines.

## Merging lakes, seas and waterways (2026-11-07)

lake-001/002 overlapped ~95% (the same lake surveyed twice, levels 1229.9
and 1232.0 m); sea-001/002 overlapped 311 of 344 km2 with levels 407.7 and
0.6 m (one start was not on the water); waterway-001/002 cross (21 m apart
at closest, 30 m wide) but their ends are 322 m apart. So a merge cannot
join the points into one route: a lake's fan from its first point could
paint land past a headland, and two waterways joined end to start draw a
line that is not there. A merged trace keeps all its points with `breaks`,
where each next run starts (`traces.parts`); fans, rivers and lengths go
run by run. The overlap check: a lake's or sea's point inside the other's
water, waterways within half their widths (crossing segments included).
The height map already painted overlapping lakes as one patch of water, so
a merge gives one name, one row and one level label.

## One list of survey kinds; lines and areas (2026-11-07)

Every kind is one row in `traces.KINDS`: group (line or area), menu entry,
fewest points, point spacing, max speed and gap, level, merge, named,
height map switch, and for one drawn by pattern its style, colour and
width (an area also its fill and symbol). WATER, CLOSED and MERGES are
derived from it. SURVEY offers the rows by group. Lines and areas drawn
by pattern are worked out by `traces.pattern` in screen pixels, as the
railway ticks are: Tk's own dash option is unreliable on Windows over 1 px
wide. An area's border is turned so its inside is on the left
(`traces.inward`), so a hostile area's ticks point in whichever way it was
flown; it is closed back to its start, a lap past it cut where it came
closest (`traces.ring`, 300 m, as a building's 8/4 m but for flying). An
area being flown has one point at first: drawing it as a polygon broke the
height map's draw, so lines and areas are drawn from their least points.

## The screen reader stopped: a locked log file (2026-11-07)

Three times the overlay went to "fix going stale" for good, with nothing in
the log (building-008 for 115 s, until END). The console had it: the log's
append raised PermissionError while RealTimeSync's FreeFileSync copied
`session.log`; the reader's error handler logged the error, which raised
again and ended the reader's thread. `make_logger` now holds lines it cannot
write and writes them, with a note, once it can. A watchdog
(`StepWatch`, `watch_reader`) logs where the reader is when one step of a
frame (game check, grab, OCR read, update) takes 15 s, or that its thread
has ended, and the overlay says "screen reader stuck". It found this cause
on its first outing ("in update: its thread is gone").

## Lost track after a slow frame; rejoin and resume (2026-11-07)

building-011: one frame took 8 s to read (contrast cuts tried in turn), the
walk went on ~40 m, and every fix after was dropped: a building allows 8
m/s over at most 4 s since its last point, 32 m, however long the gap. The
cap stops a misread getting in while standing still (building-004), but it
also meant a walk that got 32 m ahead without a fix could never catch up.
Now two dropped fixes that agree pick the trace up (`trace_rejoin`): the
second within the cap of the first, the first reachable from the last
point over the real time since it, and the two apart (a misread repeats
on a still image). Replayed on building-011's logged positions, it picked
up at the second fix; walking the rest of it, it picked up 19 times
after 1-8 drops, bridges of 32-65 m, none at a misread (those, 15 and 62
km off, fail the reach). SURVEY also resumes the trace started last
(`resume_trace`): nothing added until a fix is back near its end
(`trace_back`), and CANCEL takes it back to the points it had.

## Buildings drawn as walked (2026-11-08)

building-011 (1.5 km, arms at several angles) squared into staircases and
slivers. Tried three ways on its walk: squared, the walk smoothed
(Douglas-Peucker, 3 m), and walls snapped to 45 deg off the main ones;
the 45 deg one still missed arms that are not at 45 deg. The smoothed
walk is a choice per building (`shape`: "walked", `traces.outline`); the
wall direction in Show details is still the squared one's. The smoothing
is iterative: a recursive one could pass Python's recursion limit on a
long walk, and one run on the walk closed back to its start collapsed it
to a point (both ends the same), so it runs on the open walk.

## Maps missed a SUB change (2026-11-08)

The height map and the star map redraw by themselves only when what they
compare of the waypoints changes. The height map compared id, name, type
and position, the star map id, name and body; neither the SUB, so a new
SUB kept the old icon until a zoom redrew it. Both compare the SUB now.

## A misread spike in built-up-area-002 (2026-11-08)

Sakurasun Goldenrod, microTech, flown round at ~57 m/s (95% under 114). The
HUD was lost for a minute (09:21:35-09:22:31: "debug HUD not on screen"
three times, contrast cuts switching), and four fixes in it read x
`-170623` as `-176553`: 6 km west and 900 m higher, agreeing with each
other, so the spike went into the outline across the circle. The first came
16 s after the last good point, 375 m/s, under the areas' 3,000 m/s; the
next two would have come back in by rejoin at 235 and 223 m/s. The HUD came
back ~700 m past the start; the stretch missed was then flown again
backwards, after the start, and ring() cut it off at the lap (point 217).

Repaired by hand (backup in bak/): points 0-183, then 254 back to 218, the
re-flown stretch reversed; 221 points, a clean ring.

A tighter area speed limit does not fix this: built-up-area-001 (New
Babbage) was flown at a median 203 m/s with bursts of 460-566, and 300 m/s
would still have let two of these misreads in by rejoin. The log does not
show whether the HUD's heights were read in those frames (they would have
disagreed by ~900 m), so making them vouch could not be checked either.

**Spike check (chosen by the user).** `traces.spikes` finds runs of at most
`SPIKE_POINTS` (6) points jumped into and back out of, both jumps over
`SPIKE_JUMP` (10) times the route's median step, where the route picks up
closer to where it left than either jump. `ring()` leaves them out before
cutting the lap, so the points stay as flown and only the drawing changes,
as with buildings. END AREA says how many were left out, and the log names
the runs. On the original built-up-area-002 it finds exactly 184-187; on
every other saved trace nothing, but four points (113-116) of lake-001,
which is drawn as a fan and does not use it. A gap with no misreads (a jump
out, none back) and an arm of the area flown at the usual step are not
spikes. A misread smaller than ten steps is not caught: at New Babbage's
~200 m steps that is anything under ~2 km.

## Height map layers and opacity (2026-11-08)

Tk draws its canvas items solid: lines, polygons and text have no opacity.
Only pictures (PIL, RGBA) are see-through, which is how water and the area
washes were already drawn. So each survey kind has a level (3-6, between
the height map on 2 and the waypoints on top; `traces.LAYERS`) and the
ones drawn as pictures an opacity: the height map (blended toward the
unmeasured grey), water, area fills and buildings. Buildings became a
picture with their outline drawn over it, so right-click and the name by
the pointer now find a building by the pointer being inside its outline
(`traces.inside_ring`), not by Tk's own hit test. Lines stay solid by
choice. Water of one opacity is one picture, so a river running into a
lake of the same opacity still joins it.

## Notes saved as you type, without flooding bak/ (2026-11-08)

Survey notes are saved 1.5 s after typing stops. The first version saved
`traces.json` with a backup each time, so one long note could push all 30
of its backups out of bak/. Like the report notes, only the first save
since the survey was picked keeps a backup now (`save_traces(backup=)`).
Map options and map notes do the same.

## Maps to print (2026-11-08)

A map (`maps.py`, `maps.json`) is a view, not a picture: body, centre (unit
vector), width in m, its options, legend, compass, waypoint numbers and
notes. North is up: the frame is the flat map around its centre. It is
drawn from the data as it is each time, so new surveys show on it by
themselves.

The page (`mapprint.py`) is drawn with PIL, not the Tk canvas: canvas items
cannot be printed sharp. Every size is in mm on the page and turned into px
at the dpi asked for, so the Maps tab's preview and the print are the same
page; the height map's px widths and patterns are kept as 0.26 mm each.
The A4 layout (`maps.PAGE_MM` and on) gives a 174 x 239 mm frame; a map
framed when it was 174 x 194 kept its centre and width and only shows more
ground north to south.

Black and white is a palette, not a conversion: turned grey, hostile areas
and swamps, and water and built-up areas, come out nearly the same, orange
icons go dull and the relief goes dark under the text. Areas are hatched
instead, water gets lines across, the relief is a light grey, icons black,
and the page is saved as "L" so nothing coloured slips through.

Waypoint numbers (names off) are kept with the map, given top left to
bottom right the first time, so a printed copy and a later one agree; a
deleted waypoint leaves a gap until Renumber.

Heights on page 2 are what the data has: the highest and lowest measured
cells in the frame (not under a lake), each waypoint's `elev` and each
lake's and sea's level. Buildings stand on legs and roads and railways are
flown over, so their points' heights are not the ground's. On Sakurasun
Goldenrod many turrets sit higher than the highest cell measured (658 m
against 476 m): the height survey there does not cover the perimeter.

## A map that drew the one before (2026-11-08)

Sakurasun Goldenrod in black and white kept showing in colour, or showed
the map picked before it. Its built-up area's legend line went over to page
2, and hatching it there failed (`alpha_composite` needs RGBA; page 2 is
RGB). The error went to the console only, as Tk callback errors do, and
the preview kept its last picture. Hatching pastes through a mask now,
which works on either; and a page that cannot be drawn says so in the tab
and in the log rather than leave the last one.

## Maps as PDF (2026-11-08)

Each page goes into the PDF as one JPEG. Pillow's defaults (quality 75,
colour at half size) blur text and thin lines, so `mapprint.PDF_JPEG` asks
for 95 and full-size colour. The five maps at the time came to 0.7 to 3.2 MB
against 0.4 to 1.8 MB, and each drew and saved at 300 dpi in under a second,
so the export runs on the window's thread.

## Star map: less clutter, a POI list, down to the ground (2026-11-08)

The system map leaves moons and places attached to a body to that body's
view (`starmap.system_view`). It is a filter on top of `system_objects`, not
a change to it: `placed_bodies` goes through `system_objects`, and without
the moons there they would vanish from the planet views too. Something is
only taken off if the view that shows it can be reached, so a moon whose
planet has no centre stays, as does a place attached to a body with none (a
reset analysis does that). On the data at the time the 1,000 Mm of
`POI_RANGE_M` sat in a wide gap: Z48-013 at 93 Mm, the next out Startlight
Station at 1,815 Mm.

The POI list is rebuilt only when what it lists changes (`fill_pois`), as
the map redraws on every drag and fix and a rebuild loses the selection and
scroll. Its groups are where the map shows a POI, so Z48-013 is under
Crusader. Show in reports asks `waypoint_report`, which compares waypoints
by id: names repeat, so `place_name` alone could not say which one a report
was made at.

A pin with ground under it opens on the height map (`scl.has_ground`); one in
orbit or in space has nothing to show there, so it still opens in Waypoints.

Tk on Windows has no real dash patterns on a canvas line: it picks a stock
pen, whose dots grow with the width. `dash=(3, 4)` and `(12, 16)` drew the
same pixels at width 4, so the ring width setting leaves the dash alone.
`itemcget(..., "dash")` also returns only three characters (`12 ` for
`12 16`), so it cannot be used to check one.

Checking a window from a script: a canvas sets its `current` item from a
generated `<Motion>`, so pins can be clicked without moving the real pointer.
A process that has not declared DPI awareness gets scaled coordinates from
Tk while `ImageGrab` works in real pixels, so a grab comes out cut off; a
box "cut off" that way was measured to fit.

## Installer and updates (2026-11-08)

An Inno Setup per-user installer (`installer/sc-locator.iss`) replaces the
loose one-file `.exe`. sc-log-monitor's approach (the exe copies itself into
place and a `.bat` swaps it on update) was the model for the update check but
not the install: a real Setup gives a wizard, shortcuts and an uninstaller, and
drops the `.bat` that sc-log-monitor had to fix for an antivirus race.

- **Data moved to `%LocalAppData%\SC Locator`** for the installed program, as
  the program folder is replaced by updates. From source it stays in the
  project folder, so the test harness and the development data are untouched.
- **An update must leave by `root.destroy`, not `os._exit`**: `cmd_run`'s
  `finally` writes the height map and traces.
- **Setup and the closing program overlap.** The program starts Setup and then
  closes, so Setup's `AppMutex` check could find it still running. A silent
  Setup first waits up to 30 s for the mutex in `InitializeSetup`, which was
  tested to run before the `AppMutex` check.
- **The installer is only offered with GitHub's SHA-256** of the release file
  and only named once it matches. That shows the file is whole, not who built
  it; the installer is unsigned.
- **`offer_old_data` runs before anything is loaded.** Done afterwards, closing
  would write the empty lists in memory over what was just imported.
- **Tests of the install must not start from the Claude app.** It is a packaged
  app, so what it starts can get a redirected view of AppData. Start Setup from
  Explorer.
- To test an update without publishing: copy the project, set `VERSION` lower
  and `API_URL` to a local server giving a release record and the real Setup.

## Backup, restore and wipe (2026-11-08)

Settings > Backup, in `databackup.py`, which is handed its files and knows
nothing of the program, so its tests cannot reach the real data.

- **Restore and wipe wait for the next start.** What is in memory is written
  back as the program closes, and the OCR thread can save at any moment, so
  replacing files while it runs could be undone seconds later. Each is staged
  in `restore-pending`, the program closes normally and restarts, and
  `apply_pending_data` does it before anything loads.
- **Staged under a `.part` name and renamed when complete**, and an empty
  `restore-pending` is discarded: restoring "nothing" removes every file, so
  an incomplete request must never be able to act as one.
- **Only known names are written** from a zip: the data files and `bak/` with
  backups of them. That stops a crafted zip writing elsewhere.
- **`bak/` is filtered by name, not taken whole.** Run from source it is the
  project's `bak/`, holding code backups as well. A wipe from source must leave
  those, so the folder itself goes only if that empties it.
- **The safety copy is made once**, flagged inside the request, so a restore
  cut short and run again does not snapshot its own half-finished state.
- A wipe keeps no safety copy, as it is meant to leave nothing; its first
  question offers a backup instead.
- A new `*_FILE` constant must join `data_files()`; a test fails if it does not.

## Sharing to Discord: the design (2026-11-10)

Agreed with the user; built in phases (TODO.md). Facts it rests on:

- **A webhook can only post**, and edit, read or delete its own posts by
  message id. It cannot list a channel. Reading one needs a bot token; a
  member's own Discord token would be a self-bot, against Discord's terms.
  A token does not mean a bot that runs: the app calls Discord's REST API with
  it on Import. The bot needs View Channel and Read Message History on the
  share channels, and the Message Content intent on, or attachments come back
  empty.
- **A webhook post's author is the webhook**, so who shared an item has to be
  inside the post, where anyone with the webhook URL could type any id.
- **How SC Log Monitor links an account** (D:\projects\sc-log-monitor and its
  bot, Y:\SC Blueprint AI Agent\sc-blueprint-bot): `/blueprint-link` makes a
  10-minute code tied to your Discord id; the app posts it through the
  webhook, the running bot answers by editing that post with your id, the
  app reads it back and deletes the post. Its "guild token" is a password the
  whole guild shares, checked by the bot, not a Discord token, and later posts
  carry a user id the client chooses. It all depends on a bot running.
- **Our link, with no running bot (the user's option B):** Link account makes
  a key pair and shows a code; you post it in a share channel from your own
  account, so Discord records the real author. Every share is signed; Import
  checks it against the code its sharer posted. The code message must stay;
  deleting it withdraws that key. Needs the `cryptography` package (Ed25519).
- Choices: four channels (waypoints, surveys, reports, maps), each with a
  webhook; a changed item is posted again as an update; Share all posts every
  flagged item; height maps merge cell by cell; share is off on a new item;
  clashes are settled in the import window; deletions do nothing; imported
  items cannot be shared on; an allow list besides the blacklist, the
  blacklist winning.
- For testing, a separate read-only bot application, not the NAS bot's
  token: that gives full control of a running bot.

## Private and Share to Discord marks (2026-11-10)

Phase 1 of the above: the marks only, nothing is sent yet.

- **Every kind of item carries them the same way**: `private` and `share` on
  its record (waypoint, report, trace, height map, map), each kept only while
  true, as `private` always was on waypoints. Private wins: `set_private`
  drops `share`, `set_share` refuses a private item. `flag_saved` sets one on
  any kind by its key and saves the right file.
- **The menus say what a click does, with no tick marks.** Windows drew a
  `tk.Menu` checkbutton's tick over its text in our font and colours. Each way
  is offered when it would change one of the rows picked, so a mix offers
  both; asking "are all of them shared" first never offered Stop sharing on a
  selection holding private items, which never are.
- A trace merged with a private one is private. Imported reports drop both
  marks (`prepare_report_import`), so a file cannot arrive set to share;
  waypoint imports already dropped them (`IMPORT_FIELDS`).
- Sorting by a column (`sort_key`): numbers by value, a sign only at the start
  or after a space (railway-001 has no minus), thousands commas dropped but
  not the commas between the Reports coordinates (12850,0,0).

## Discord sharing logic: discordshare.py (2026-11-15)

Phase 2 of the design above: no network, no window, tested on made-up
messages shaped like Discord's REST API (tests/test_discordshare.py).

- **One item per post**: readable text for people (the caller's, cut to
  2,000 characters) and an attachment `scl-item.json` for the program:
  `{v, kind, id, item, at, key, sig}`. The text cannot hold it: traces run
  to hundreds of kB. Our own Private and Share marks are taken off first.
- **Signed with Ed25519** over the canonical JSON (sorted keys, no spaces),
  which survives a JSON round trip, floats included. `cryptography` is
  imported only inside the key functions, so the program starts without it.
- **Link code** `SCL-LINK <public key>`, posted by the member. Codes from
  webhooks do not count, and a key posted by two members is the first
  one's, so copying someone's code does not make their posts yours. Gap
  left: if the real owner deletes their code and a copy stays, the copier
  gets the posts. Closing it would need the member's Discord id in the
  signed data, which they would have to look up.
- **An item's uid** is key/kind/id: a waypoint's or map's id, a report's
  key, a trace's name (a rename makes a new item), a height map's body.
- **Histories** (for discord.json, kept by the caller): `posted`
  ("kind/id" -> hash, message, at) decides Publish new; `imported` (uid ->
  hash, ours, at) tells an update from what we already have.
- **sort_imports** order: unreadable, unlinked or forged posts are errors;
  our own posts and chat are left out; of an item only the newest post that
  verifies counts, so a forged newer one cannot hide it; then blacklist
  (wins), allow list (empty lets everyone in), the record checks
  sc_locator already has for shared files, history, clash. The checks and
  the clash test are passed in, so this module does not load sc_locator.
  Trace, height map and map have no checks yet: errors until phase 5.
- **Imported items carry `from`** (user, name, uid; `mark_imported`), and
  `set_share`, `shareable` and `flag_items` refuse to share them on.
  Phase 5 must set it after `prepare_import`, which keeps only
  `IMPORT_FIELDS`, and grey out Share to Discord for such rows.

## Settings > Discord and Test connection (2026-11-15)

Phase 3. `discord.json` holds the webhooks, the read token, the private
key and both histories (`discordshare.load_settings` / `save_settings`).

- **Secrets, so never copied**: not in `data_files()` (the backup test
  excludes `DISCORD_FILE` by name), written in one step without a `bak/`
  copy, git-ignored. A restore leaves it; a wipe deletes it (an extra of
  `apply_pending`). A restore can leave the histories naming items that are
  gone: phase 4 and 5 must take a missing item as never posted / new.
- **A file that cannot be read is never saved over**: the page says so and
  offers nothing, as the file may hold the only copy of the key.
- **Saved 600 ms after typing stops**, as the other settings save at once;
  a notebook tab click does not reliably take focus off an entry.
- **Allow list and blacklist are kept as typed lines**, an id (17-20
  digits) at the start of each and anything after it a note; `user_ids`
  reads them. A line without one is pointed out under the box.
- **The token is shown as dots**; the webhooks are not, so a pasted URL
  can be checked by eye.
- **discordapi.py** does the calls with urllib (GET only so far): a 429 is
  waited out as Discord asks (`retry_after`, at most 30 s, 3 tries).
  Webhooks are asked without the token. Test connection reads up to 500
  messages a channel to find the link code, and checks the Message Content
  intent by the application's flags (bits 18 and 19), as the REST API
  cannot otherwise tell it is off: messages just come back empty.
- Tried on a real test server (2026-11-15): four channels, a webhook in
  each, a read-only bot invited with only View Channels and Read Message
  History. Test connection passed every line, link code found. Setting it
  up: the Developer Portal's Bot Permissions box grants nothing (the
  invite URL's permissions make the bot's role), and a bot can be renamed
  only about twice an hour; a refused name blocks the whole Save.

## Publish new and Share all (2026-11-15)

Phase 4: the two buttons in Settings > Discord > Share.

- **The items are copied first** (`shareable_items`, under the state
  lock, through JSON) and posted from the copies on a thread, so editing
  while it runs cannot change what goes half way through a post.
- **One post each**: `POST /webhooks/{id}/{token}?wait=true` as
  multipart (payload_json + files[0]), so Discord answers with the
  message and its id. `allowed_mentions: {"parse": []}`: a waypoint named
  "@everyone" pings nobody.
- **Noted as it goes**: each post goes into `posted` and discord.json is
  saved at once, under the lock the settings page saves with (its own
  saves rewrite the whole dict). A run cut short does not post again what
  already went.
- **Failures**: a channel with no webhook, or whose webhook is gone
  (401/403/404), fails its items without trying again; no network stops
  the run; a 429 is waited out (5 tries a post). A file over 10 MB is
  refused (the limit without boosts); the largest height map is ~70 kB.
- **The readable text** (`share_text`) is Copy's waypoint text; for the
  others a line saying what it is. Reports do not use Copy's lines: those
  are worked out from where you are now, which a post must not give away.
  An update is prefixed "Update: ".
- Tried on the test server (2026-11-15): Publish new posted 148 items
  (95 waypoints, 29 reports, 16 traces, 3 height maps, 5 maps) with no
  error in session.log; none of them private. Run again it posted
  nothing; a map changed went alone, as an update.
- Not yet: posting on a change without pressing anything, and a column
  saying whether an item has gone.

## Import from Discord (2026-11-15)

Phase 5: Settings > Discord > Import... opens a window listing the
channels' posts by group (sort_imports), to take in or skip.

- **Reading**: each webhook gives its channel id; every message of each
  channel is read with the token (100 a page), and post files are
  downloaded 8 at a time from the file server (no token there), except our
  own latest posts, which are left out anyway. ~150 files: a few seconds.
  A file that cannot be downloaded shows its post as an error.
- **Checks** for surveys, height maps and maps are new
  (`check_trace_record`, `check_heightmap_record`, `check_map_record`);
  waypoints and reports use the file-import checks. All in
  `DISCORD_CHECKS`.
- **Clashes** (`discord_clash`): a waypoint by nearness (1 km, as file
  import), a report by its place (same key, or a place in space nearby), a
  survey or map by name. Asked one by one with the file import's
  Yes / No / Replace window: Yes takes it in as well (a survey or map
  under "name (sharer)"), No skips it, Replace puts it in place of the
  first clash. A report for a place we have can only be replaced.
- **Taking in** (`take_in`): the file-import preparation (an "Imported on"
  note, a waypoint id of ours), then the `from` mark. An update goes in
  place of what it came in as, keeping its id or name and our Private
  mark; one whose item we deleted comes in as new. A map gets an id of
  ours and loses its `numbers` (keyed by the sharer's waypoint ids).
- **Height maps are merged, never marked `from`**: cells we lack are
  added, ours kept where both have one, so taking it in again changes
  nothing. A grid of another size is refused. Not marked, because our own
  surveying keeps adding to the same record: marking it would stop us
  sharing our own cells. Sharing it does post the merged cells too.
- **Skipped** (`record_skipped`): not offered again until the sharer
  changes it; listed apart as "Skipped before", where it can still be
  taken in. Taking one in clears it.
- Share to Discord is greyed out for an item with `from`: in the
  right-click menus, a waypoint's Edit..., a map's tick.
- Tested with a second copy of the program in another folder as a second
  member (one copy runs at a time: the single-instance lock), its own key
  linked from the same Discord account (2026-11-15). It posted 5 items;
  Import took in the new waypoint and map, merged nyx1 (no cells new),
  replaced railway-001 on REPLACE, skipped Grim Hex on NO; the map
  changed and posted again came in as an update. No errors in either log.
  A map that comes in is numbered afresh by our own waypoints when drawn.
- **The admin's guide** is DISCORD-SETUP.md (phase 6): channels,
  webhooks, the read-only bot, keeping its role to the four channels,
  what to hand out, what to do when something leaks, and what each Test
  connection line means.
- **Newest by the signed time, not the message** (2026-11-15): anyone
  can upload an old post file again, and as the newest message it would
  have rolled items back. `sort_imports` now orders an item's posts by
  the `at` inside the signed payload, then the message id; and a post
  older than the version we took in (`posted`, kept in the imported
  history from now on) counts as already had, so deleting the newer post
  does not bring the old one back either. Imports noted before this have
  no `posted`, so for them only the first rule holds.
- **A fifth, link channel** (2026-11-15): members post their codes in
  it, so the four share channels can be closed to members' messages
  (webhooks ignore channel permissions). It has no webhook: Settings >
  Discord > Links takes its channel link (or id). Read on Import and by
  Test connection with the others; codes in the share channels still
  count. Pasted text and other files in the channels were always passed
  over; they only cost Import time, as every message is read.
  First try: a webhook URL went into Links, like the four boxes above it,
  and the channel was skipped as "not a channel link". Links now takes a
  webhook URL too (`discordapi.link_channel` asks which channel it is in).
  Then tried on the test server with the channel's link: Test connection
  passed, code found in #scl-links.
- **The sample data is marked** (2026-11-15). Everyone who restored the
  release's sample zip had the same items as their own, and Share all
  would have filled an org's channels with copies under each name.
  `make_sample_data.py` now builds it: every item but a height map gets
  `from: {"name": "SC Locator sample data"}`, so it cannot be shared on;
  private items and items from someone else stay out; no settings, no
  survey being resumed, no bak/. Height maps unmarked, as on import.
  Checked by restoring a built zip in the tests' sandbox.
- **Remove from Discord** (2026-11-15). Stop sharing or Make private
  left every post up, and others kept taking it in. Now `posted` keeps
  every message an item went out as (`messages`; an entry from before
  has only `message`), and wherever sharing is switched off for a posted
  item (`offer_unpost`: the three right-click menus, Edit..., a map's
  ticks) it asks; Remove deletes each through its channel's webhook
  (`discordapi.unpost`, DELETE on the webhook's message) and forgets the
  item, so shared again it goes out afresh. A webhook deletes only its
  own posts: for one made by a webhook since replaced Discord says
  "Unknown Message" (10008), as for one deleted already, so that is
  reported, not counted as removed. A webhook gone (10015) keeps the item
  noted to try again. Deleting an item still does nothing on Discord.
  First try (test server): Arccorp Mining Area 061, posted at 08:37 and
  again as an update at 08:41 before `messages` existed, lost only the
  08:41 post; the 08:37 one stayed, unknown to the history, and was
  deleted by hand. Only items posted before this change are affected.
  Tried again for maps: posted, removed, gone. Feedback, asked for after
  that try: a small window by the pointer counts the posts while they go
  ("post 2 of 3"), then a message lists each item deleted with its number
  of posts, and what was not. Publish new's end message likewise lists
  each item posted, updates marked, the first 40.
- **The key goes in backups** (2026-11-15). A new key (new PC, wipe,
  reinstall) made every item a new one, posted again under new uids, and
  clashing for everyone. The settings are now two files, one dict in
  memory: `discord.json` keeps the org's secrets (webhooks, token), never
  backed up; `discord-id.json` (`DISCORD_ID_FILE`, in `data_files`) keeps
  key, link channel, lists and histories, backed up and wiped like the
  rest. Until it is first written, `load_settings` reads them from
  discord.json, where they all were. A restore from a backup without it
  (older ones, the sample data) leaves ours: `apply_pending(keep=...)`.
  The trade: a backup zip now lets whoever holds it sign as you; it
  already held all your private waypoints.
- **Replace hands the item over**: a survey of ours replaced by a shared
  one is then theirs (`from`), so no longer ours to share, even when the
  two were the same (railway-001 in the test).

## No console, no commands (2026-11-15)

The empty box at every start was the console window. The .exe was built
as a console program (`console=True`), so Windows opened a console before
any of it ran; `hide_own_console` closed it only once Python and every
module had loaded, a second or two later. Now:

- **Windowed build** (`console=False` in the spec). The .exe takes no
  arguments: `run_program` replaces argparse. `sys.stdout` and `sys.stderr`
  are None in a windowed build, so they are pointed at devnull first.
- **Gone**: `run --console` (text readout), `list`, `rename`, `delete`
  (the Waypoints tab does these), `convert`, `calibrate` and
  `--allow-multiple`. A test copy beside the real one (as for the Discord
  test with a second member) can no longer start; if a later test needs
  it, let the single-instance lock cover one data folder.
- **Errors go to the log**: `log_errors` hooks `sys.excepthook`,
  `threading.excepthook` and `Tk.report_callback_exception`. Run from
  Python they still print too. Nothing is kept while the log is off.
- **Settings > Other > Diagnostic log**: `log` in the config, `set_log`
  swaps `state.log` at once. `LOG_FILE` is `session.log` in the data
  folder, not in `data_files` (not backed up).
- **A second start** shows "SC Locator is already running" by the pointer.
  Before, its message went to a console that had already been closed.
- **Settings > Other > Find HUD text** (`find_hud`): every screen, again
  and again for 30 s, so there is time to switch to the game. Found: saves
  `monitor` and `region` at once; the reader uses them from its next frame
  and the overlay moves to that screen (its `refresh` watches
  `cfg["monitor"]`). Not found: says why, in this order: the game is not
  running, a screen came back black (exclusive fullscreen), no HUD text.
  The calib PNGs are no longer written.
- **Screen sizes**, on synthetic screens (tests/test_ocr.py): found and read
  at 1920x1080 (11 and 15 px text), 3440x1440 (15 px) and 3840x2160
  (22 px); 1-2 s a screen. Text of 8-9 px (1366x768 if the HUD shrinks
  with the screen) was not found at any `scale` (2-4) or `contrast_radius`
  (3-9) tried; at `scale` 3, 11 px failed too. Whether the game's HUD
  text grows with the resolution is not known; no real capture other than
  2560x1440 has been tried.

## First start and the session QR code (2026-11-15)

- **First-start window** (`first_setup`), before the main window: the
  steps (Borderless Window, `r_DisplayInfo 2`, QR code may be on or off,
  look at a dark area) and **Calibrate** / **Skip**. Calibrate runs
  `find_hud`; found saves `monitor`, `region`; not found says why and
  offers Try again. Calibrate (found) and Skip set `setup_done`; closing
  with X leaves it for the next start. `keep_settings` writes the config
  file directly, as there is no state yet.
- **When it shows**: `load_config` writes `setup_done: false` only when it
  creates the config file. `DEFAULT_CONFIG` has `true`, so a config from
  before (no key) counts as done. A wipe deletes the config, so it shows
  again; a restore or the old-data import brings a config with it, so not.
  Not limited to the .exe.
- **The QR code** (`r_DisplaySessionInfo`) sits in the top-right corner,
  200 px square at 2560x1440 (`SESSION_QR_SIDE` = 0.14 of the screen
  height, assumed to scale with height), and pushes the HUD left by its
  width. On two real PTU screenshots (examples/, kept local) `find_region`
  found the HUD both ways, and the QR code inside the area did not stop a
  read. But the area's left side came from how far the rows near CamPos
  reach: with a short location row, an area found with the QR code off
  started at 1896 px, while the CamPos row with it on starts at ~1830 px,
  so nothing read. Now: text ending more than half a QR side short of the
  right edge means it is on (area already fits both ways, right edge goes
  to 1.0); otherwise the left side moves out by one QR side.
  tests/test_ocr.py covers both screenshots and the short row, and fails
  with `SESSION_QR_SIDE` at 0.
- On those screenshots `find_region` took 3.4-3.9 s a screen, not 1-2 s.

## The panel and the left menu in sections (2026-11-15)

The HUD panel and the star map's left menu hold the same sections: Location
(with the report on this place), Target, Survey, Analysis, Waypoints. The
main window has every HUD function, for a second screen without the HUD.

- At a bottom anchor (the usual `br`) a section's title row is under what
  it holds: opening it grows the panel upward, and the title just pressed
  stays under the mouse. At a top anchor, the other way round. Status,
  CLOSE and QUIT sit by the anchored corner.
- Section titles fold on press, not release, like the HUD's buttons.
- Every section starts folded. One opened or folded by hand stays so for
  the next start (`hud_sections` and `menu_sections` in the config, by
  title; the menu's "not analysed yet" box by that name, as its title
  changes). One the program opens (a survey or run starting, a result
  waiting, a new target) is not kept. The report in Location is kept the
  same way, as `Report` in those settings; shown at a start it stays inside
  Location if that is folded.
- A section's main button is in its title row while it is open; a folded
  section shows only its title (asked 2026-11-15). Survey and Analysis open
  by themselves when one starts, Analysis again while a result waits for
  KEEP / DISCARD.
- The report sits with the location, as it was liked in game: REPORT /
  HIDE in the Location title. Hiding it no longer keeps the result; KEEP
  does (it clears `state.replaced`), in either window.
- An analysis finishes in the HUD's 250 ms loop (`poll_analysis`), which
  runs while the HUD is hidden too; the main window only shows the result.
- The main window has one button at the top left, collapse / menu
  (`show_menus` in `open_main`, kept as `menu_collapsed`), and the tabs to
  its right on the same row: the main notebook's own tabs are never drawn
  (a tab layout of [] on its own style, `Main.TNotebook`, so Settings'
  section tabs stay), a `Tab.Toolbutton` radio button each stands in, and
  `<<NotebookTabChanged>>` lights the right one when a page is picked from
  elsewhere. Collapse hides that row and every tab's `.panels`, re-packed
  in place by the sibling each was before. It took over from the star
  map's own ◀ button.
- The Height map and Maps tabs have the same folding left menus
  (`kept_section`, kept in `menu_sections` as "Height map: Show",
  "Maps: Legend" and so on; the star map's keep their bare titles). The
  Maps tab's options moved from a right-hand panel into its left menu, so
  the page preview has that room. Framing a new map opens the Height map's
  Map section, for Save and Cancel.
- Shared by both windows: `toggle_target`, `compass_arrow`, `label_place`,
  `discard_analysis`, `survey_menu_items` / `fill_menu`, `to_name`.

## Starfield background image (2026-11-15)

- `backgrounds/starfield-3840x2160.png` is the main window's default
  background (see the next section); `assets/starfield-grok-2816x1584.png`
  is the original it was made from.
- The original came from Higgsfield's Grok Imagine 2.0 (request
  `01a1dee0-e73d-7813-b5e8-5af80da3ce03`, about $0.08), generated through a
  separate Higgsfield Studio app in `D:\projects\higgsfield-studio`.
  Higgsfield's image models stop at 2K, so the 4K file is the original
  enlarged with Lanczos, plus 3,000 sharp coloured stars added by a script
  (fixed seed 7, screen blend).

## One picture behind the main window (2026-11-15)

Tk widgets cannot be see-through, so the picture is not drawn in the window
at all:

- The main window's background colour (`BG`, `#05080c`) is made
  see-through (`-transparentcolor`, a Windows colour key), and a borderless
  window holding the picture sits straight behind it (`Wallpaper`). Tables,
  input boxes and buttons stay solid; anything in `BG` shows the picture.
  There is no half see-through: a widget is solid or clear. Only canvases
  can lay a half see-through box over the picture (the star map's text
  boxes, the pills' insides). Real see-through menus everywhere would mean
  another toolkit (Qt), not considered for now.
- Windows lets clicks through the see-through pixels, to the picture window
  behind. So a canvas dragged on its empty space (the star map) draws its
  own crop of the same picture first (`Wallpaper.under`), and the pills do
  too. Nothing may be drawn in exactly `BG` where clicks matter: toned
  pictures have their `BG` pixels nudged by one step (`tone_down`), and the
  dark text and slash edge on pills use `PILL_DARK`.
- The picture window is placed behind with `SetWindowPos(pic, win)`, never
  with a Tk `lift`: lifting fires `<Configure>` again and looped (the first
  try hung white). Its geometry must be applied (`update_idletasks`) before
  that stacking call, or it stays at the screen's top left.
- `win.bind("<Configure>", ...)` replaces earlier bindings: the font refit
  one, bound later, silently dropped the picture's, so the picture stayed
  put when the window moved. Bind with `add="+"`.
- Every picture is toned to 40 % brightness and half its colour when
  loaded (picked from four options shown in the app); it competed with the
  map at full strength.

Two Windows faults found on the way, both handled in `main_window.py`:

- **A colour-keyed window's title bar stops taking clicks** after it has
  been maximised or snapped (Win+arrow, or dragged against an edge) and
  back: clicks fall through to the desktop, so the window can neither be
  dragged nor brought forward. Styles, rectangles and regions are
  unchanged; redrawing the frame, `FRAMECHANGED`, a resize, or switching
  the colour key off and on do not help. Taking the frame off for an
  instant (`WS_POPUP`) and putting it back does: `Wallpaper.refit_frame`,
  300 ms after a resize settles, once the mouse button is up.
- **Tk's `-fullscreen` always fills the main monitor** (Tk 8.6.15), even
  from a window on the second one, and leaves the window topmost (above
  every program, covering the typing box of whatever was in front). Full
  screen is done with Win32 instead (`FullScreen`): frame off, sized to the
  window's own monitor, put back as it was. `Wallpaper.stack` also clears
  topmost from both windows, whatever set it.

The program is DPI aware at run time (the main window is laid out in real
pixels), so tests of these windows have to be too
(`SetProcessDpiAwareness(2)`), or they see Windows' scaled coordinates.

## The star map's left menu as pills over the map (2026-11-15)

Picked by the user from mock-ups: "grows in place" (an open pill becomes
the light-blue head of a rounded box, the pills under it move down) over
"flies out" (box to the right of a fixed pill column). The map must not
move or zoom as sections open and close: easier on the eyes.

- The map canvas fills the whole tab; the menu is drawn **on** it
  (`PillMenu`, `MenuPill`), not in a frame beside or over it. A frame over
  the canvas would show the window's picture through its `BG` gaps, not
  the map; canvas items show the map between and through the pills
  (their RGBA images blend over it).
- Pills, boxes and texts are canvas items tagged `menu` / `menuart`; each
  box's contents is a frame in a canvas window item, hidden while folded.
  `StarMap.draw` deletes everything but `menu` and raises `menuart` after.
  Clicks, the wheel and right-click on a `menu` item leave the map alone
  (`on_menu`).
- Inside a box `BG` would show the picture, not the box: `on_box` recolours
  the contents to `BOX` (`#070B10`), with `Box.TCheckbutton` and
  `Box.TMenubutton` styles for the ttk ones.
- All pills are as wide as the widest box. Laid out again only when a
  title, an open state, a box's height or the font changes (the once-a-
  second `fill_sections`, and each box's `<Configure>`).
- Found on the way: pills with the same look share one cached picture; a
  second `PhotoImage` stored under the same key replaced the first, and Tk
  blanked every pill but the last. The cache now returns the one already
  made.
- With every pill open, a short window cuts off the bottom ones; no
  scrolling.

## One look everywhere (2026-11-22, v1.6.0 / v1.6.1)

Style A, picked from mock-ups: light-blue pill buttons, rounded fields and
drop-downs, round ticks, thin scroll bars, pill tabs; boxes with a filled
title pill and a rounded outline; pop-ups and right-click menus as such
boxes too. v1.6.1 is feature complete: further work only on bugs or
requests.

- **ttk image elements**, not per-widget code: `pill_theme` draws the
  pictures with PIL and gives every ttk class a layout built on them, so
  any control made later gets the look. Elements cannot be redefined, so a
  change of Windows scale makes new ones under new names (`A<n>.button`).
  An image element's border is also its inner padding unless `padding=`
  is given; without it a 30 px pill made a 52 px button.
- ttk buttons are at least 11 letters wide unless `width=0`: that, not the
  padding, pushed DELETE off the star map menu.
- **BG is the window's colour key: see-through and click-through.** Anything
  clickable needs a filled inside (`PILL_FILL`); the Settings tabs drawn
  with a see-through inside took clicks only on their outline and letters.
- **Boxes** (`RoundFrame`, a LabelFrame): the picture is a label placed over
  the whole frame (`bordermode="outside"`, else it misses the title row)
  and lowered. The title's own room (`labelwidget`) covers part of the
  picture, so it shows its own crop of it.
- **Pop-ups** (`popup`): frameless (`overrideredirect`), corners in
  `POPUP_KEY` made see-through, dragged by the title, x / CANCEL / Escape.
  Tk's `transient` does not keep a frameless window over its owner: a click
  on the main window covered a modal pop-up and the program looked frozen
  (v1.6.0). `owned_by` sets the Windows owner (`GWLP_HWNDPARENT`) instead;
  fixed in v1.6.1.
- **Right-click menus** (`PopMenu`): a canvas in a frameless window, titled
  with what was clicked; takes tk.Menu's `add_command` / `add_separator` /
  `delete` / `tk_popup`, so the code filling menus is unchanged. Closes on
  a pick, Escape or focus leaving it. SURVEY's choices are pills in the
  Survey box instead (`choice_groups`).
- The star map's Waypoints list shows names only, cut with "..."
  (`fit_text`); its width (`POI_LIST_PX`) sets the whole menu's, and long
  readout lines wrap at it. The Maps list is as tall as its lines, at most
  what the column has room for (`fit_list`).
- Left as they were: the drop-down boxes' lists (Tk's own, recoloured), and
  ticks still pass clicks between letters (their label background is BG).

## The New waypoint window over the game (2026-12-13, v1.7.0)

The pin's left-click opens a window to name and set the waypoint before it
is stored. Getting it usable over the game took several rounds; what held:

- **Windows gives the keyboard only to the program that had the last input.**
  Over the game that is the game: F is held for the cursor, and its repeats
  keep going there. Asked for once the window was built, the keyboard was
  refused, and an Alt key press (documented to unlock it) did not help
  either. Taken *in the pin's click* (`do_save_ask`: `set_no_activate(root,
  False)`, then `take_foreground(root)`), when this program had the last
  input, it works; the window then takes it from its own program with
  `focus_force`. Handed back to the game in a `finally`.
- **F still held is not typed** (`ignore_held_key`): F presses into the name
  and note are dropped until F is let go.
- **Tk's drop-down lists went behind the window** because `keep_on_top`
  raises the overlay four times a second and the window is owned by it, so
  it came up too, over its own list. `keep_on_top` now skips while a list is
  open (`tk_list_open`: a visible window of this thread titled "popdown"),
  as it already did for Windows menus. Tk sets the list topmost itself.
- **Settings switches did not respond**: clicks on the main window's
  see-through background fell through to the picture window behind it
  (`Wallpaper`). It now passes a click on to the button or switch under it
  (`click_through`, `widget_at`).
- **The game drops simulated input from every program** (mouse and keys sent
  with `SendInput`), so none of this can be tested by script while it runs:
  test with Notepad standing in for the game, and in game by hand.
- The first position in deep space takes about 10 s after the readout
  appears (3 matching readings, each trying every contrast cut); a pin
  click before that says "no fix". Left as it is (user, 2026-12-13).
- In the window, SUB is labelled Type; Settings and messages keep SUB (the
  Waypoints list already has a Type filter, POI/Survey).

## Still open

- Two errors from the screen reader's side, each costing one frame:
  `Coordinate 'lower' is less than 'upper'` (a crop, seen on two days)
  and `cannot write empty image`. Not investigated.

- `HDG` is course over ground, not facing — wrong whenever hovering, strafing
  or reversing. Still mislabelled on the overlay.
- `to_latlon` divides by zero on `(0,0,0)` — currently unreachable, one gate
  change away.
- `BODY_RADII` covers Stanton, Pyro and Nyx I; the rest of Nyx is absent.
  Not harmless: without an entry the radius is voted on, and on Nyx I a
  misread 16,066 let fixes 625 km from the centre through (2026-10-16). Nyx I
  prints 1,000,000 and the height identity holds against it to the millimetre
  (3,052.095 m both ways), so it is in the table now. Add the other Nyx bodies
  the same way as they are visited.
- The panel rebuilds its waypoint list once a second to refresh distances. The
  selection is restored by name, but a `Listbox` is the wrong widget for rows
  that change under the user.
- `render()` still says "readout not found - try Find HUD text in Settings >
  Other" when the real cause is usually the HUD being off. The panel's own status line says the right
  thing; this one does not.
- Naming a Lagrange point as `HUR-L1` needs each body's centre in system
  coordinates. ANALYSE now measures it (see "Body analysis"), so this only
  waits on enough bodies having been analysed.
- Hurston, ArcCorp and Clio still carry their 8-9 day old spin
  anchors; each is re-checked the first time the ship is near it with both
  position rows readable. Whether a planet's rotation phase differs between
  servers has not been ruled out -- the re-check covers it either way.
- How the HUD names Pyro's moons has not been seen. `fuzzy_body` matches a
  moon by its own name; a moon printed only as `pyro5a` would be taken for
  its planet.
