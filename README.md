# SC Locator

A small overlay for **Star Citizen** that tells you exactly where you are, lets
you save spots as waypoints, and guides you back to them with distance, bearing
and a turn hint.

It works by reading the game's own debug text off the screen (screen capture +
OCR). It does **not** read game memory, change game files or send input to the
game.

- Windows only
- One installer, nothing else needed (no Python, no Store, no admin rights;
  the OCR engine is packed inside)
- Tells you when a new version is out and installs it for you
- Your waypoints are stored in a plain JSON file in `%LocalAppData%\SC Locator`

---

## Contents

- [Quick start](#quick-start)
- [Updates and uninstalling](#updates-and-uninstalling)
- [What it shows](#what-it-shows)
- [Features](#features)
  - [Live location](#live-location)
  - [Status pin](#status-pin)
  - [Waypoints](#waypoints)
  - [Navigating to a waypoint](#navigating-to-a-waypoint)
  - [Orbital markers](#orbital-markers)
  - [Deep-space waypoints](#deep-space-waypoints)
  - [Body analysis: spin, sun, sunset](#body-analysis-spin-sun-sunset)
  - [Places in space and station info](#places-in-space-and-station-info)
  - [Main window: star map, waypoints, reports](#main-window-star-map-waypoints-reports)
  - [Sharing waypoints and reports](#sharing-waypoints-and-reports)
  - [Marking items private or to share](#marking-items-private-or-to-share)
  - [Discord settings](#discord-settings)
  - [Survey mode: your own height map](#survey-mode-your-own-height-map)
  - [Maps to print](#maps-to-print)
  - [Automatic backups](#automatic-backups)
- [The panel, button by button](#the-panel-button-by-button)
- [Settings](#settings-locator_configjson)
- [Files it creates](#files-it-creates)
- [Troubleshooting](#troubleshooting)
- [Known limitations](#known-limitations)
- [Building from source](#building-from-source)
- [Credits and licences](#credits-and-licences)

---

## Quick start

1. Download `sc-locator-setup.exe` from the
   [Releases](../../releases) page and run it. It installs for your Windows
   user only and asks for no admin rights.
2. In Star Citizen, set the display mode to **Borderless Window**. Nothing can
   draw over exclusive fullscreen.
3. In game, open the console with `~` and type:

   ```
   r_DisplayInfo 2
   ```

   This turns on the debug text in the top-right corner. It resets every time
   the game restarts, so do it each session.
4. Start **SC Locator** from the Start menu. The first time, a window repeats
   these steps: look at a dark area, press **Calibrate** and switch to the
   game, and it finds where the HUD text is on your screen. **Skip** leaves
   that for later (Settings > Other > Find HUD text). Then a small coloured
   dot (the **pin**) appears in the bottom-right corner of the screen.
5. When the pin turns **green** you have a position fix.

To click the overlay while in game, hold **`F`** (the game only shows a mouse
cursor while `F` is held), or alt-tab.

> **Windows SmartScreen** may say "Windows protected your PC" because the
> installer is not code-signed. Click **More info → Run anyway**. Some antivirus
> tools flag packed Python programs by mistake; the full source is in this
> repository if you would rather build it yourself.

---

## Updates and uninstalling

**New versions.** The program looks for a new version each time it starts. When
there is one, a line appears at the top of the main window; click it to read
what changed and install it. **Install now** closes SC Locator, saves
everything, installs the new version and starts it again. It never interrupts
you on its own.

**Settings > Other** shows the version you have, any newer one, the latest
release notes, and a **Check for updates** button.

**Coming from a version before 1.4?** Those were a loose `sc-locator.exe` that
kept its files beside itself. On the first start after installing, choose that
folder and your waypoints, settings and maps are copied over. The old folder is
left as it was; delete it yourself once you are happy.

**Backing up everything.** **Settings > Backup** puts all your data, with its
automatic backups, in one zip file in a folder you choose. **Restore
everything** replaces all your data with such a zip and restarts SC Locator; the
data you had is kept in `bak\before-restore-*.zip` first, and Restore can read
that too. It is also the way to move to a new PC. The zip is not encrypted.
Your Discord **link key** and share history (`discord-id.json`) are in it,
so on a new PC you keep sharing as the same member instead of posting
everything again; anyone holding the zip could sign posts as you, so keep
it to yourself. The org's webhook URLs and read token (`discord.json`)
are never in it: on a new PC you paste them again. Restoring a backup
that has no `discord-id.json` (an older one, or the sample data) leaves
yours as it is.

**Sample data.** Each release also attaches `sc-locator-sample-data.zip`:
waypoints, reports, height maps, surveys and maps to start from. Restore
it with **Restore everything** on a new install (it replaces all your
data). Its items are marked as sample data, so they cannot be shared to
Discord; your own surveying added to its height maps can be.

**Wiping everything.** **Settings > Backup > Wipe all data** deletes all your
data, including the automatic backups and the Discord settings, after
asking twice, and restarts SC
Locator as new. This cannot be undone. Backups you saved elsewhere are not
touched.

**Uninstalling.** Use Windows' *Installed apps*. Your data in
`%LocalAppData%\SC Locator` is kept; delete that folder too if you want it gone.

---

## What it shows

Right-click the pin to open the panel. The top part is where you are:

```
Current location: stanton, euterpe
Status: fix live
FOB Abandoned Stanton4c FOB2
LAT   -0.835
LON +119.609
H   457 m ground / 7.8 m up
```

Below that, when a target is set, is where you are going:

```
TARGET microtech-003
VIA  OM-3  then 12.4 km over ground BRG 091
DIST 8.91 km surface / 8.93 km direct
BRG  087 E   HDG 064   turn RIGHT 23
ALT  -1.2 km vs you
```

Next to the target block is a compass arrow pointing the way to turn.

Below that is the list of every saved waypoint, grouped by `system / body`,
as a table: `Location`, `Distance`, `HDG`, `LON`, `LAT`. Distance and bearing
are filled in for the ones on the body you are on; LON/LAT for every waypoint
on a body.

---

## Features

### Live location

Read from the game's debug HUD about once a second:

| line | meaning |
|---|---|
| `Current location` | star system and body (planet or moon) you are at |
| place name | the game's own location name (outpost, city, station) |
| `LAT` / `LON` | latitude and longitude on the body, in degrees |
| `H` | height of the ground below you, and how high above that ground you are |

Above 100 km over a body it says **In Space near &lt;body&gt;** instead,
because at that range the body is only the nearest bearing, not where you are.

OCR makes mistakes, so the program checks every reading before it believes it:
body names must repeat for a few frames, the radius comes from a built-in table
of known bodies, and heights are only shown when the HUD's numbers agree with
each other. A bad frame is dropped, not shown.

### Status pin

When the panel is closed, only the pin is shown. Its colour tells you the state:

| colour | meaning | what to do |
|---|---|---|
| grey | game not running | start the game |
| amber | game running, but no debug HUD | press `~`, type `r_DisplayInfo 2` |
| green | position fix is live | — |
| amber | fix going stale (no good reading for a few seconds) | look away from bright light behind the HUD text |
| blue | HUD is up but no body in range (between planets) | normal in deep space |
| red | capture error | switch on the diagnostic log (Settings > Other) and check it |
| red | screen reader stuck (one step of reading a frame took 15 s or more) | check the diagnostic log |

- **Left-click the pin** to save a waypoint where you are. It works in flight.
  The place is taken at the click and the New waypoint window opens beside the
  pin: name, Type, QT, private, share, note and, in deep space, the body it
  is shown around. SAVE (or Enter in the name) writes it; CANCEL, its x or
  Escape drop it. The window takes the keyboard from the game and hands it
  back when it closes. It starts with no field active, and the F you hold for
  the mouse cursor is not typed until you let go of it: click a field to type
  in it. The result ("saved hurston-004" or the reason it refused) shows
  beside the pin for a few seconds.
- **Right-click the pin** to open the panel. Right-click again to close it.

### Waypoints

A waypoint is a saved position on a body (or in deep space).

- **Save** with a left-click on the pin, or **SAVE** in the panel. It is
  named automatically, e.g. `microtech-003`. Rename it later in the panel.
- Each waypoint stores the body, system, position, the ground's elevation and
  how high above the ground you were, and the time saved.
- A save is **refused** if the latest reading contradicts itself (for example a
  misread digit in the position). Just click again a second later. This stops
  bad readings from becoming waypoints that look fine but point to the wrong
  place.
- Stations in orbit (Port Tressler, Everus Harbor, Grim HEX) can be saved too;
  they turn with their planet, so they are saved in the planet's frame like a
  spot on the ground.
- The list shows **all** waypoints, grouped by `system / body`, with the body
  you are on first.
- Every waypoint has a **type**: **POI** (point of interest: one you saved) or
  **Survey** (the marker a survey leaves where it started, see below). The
  star map shows POI waypoints and the height map survey ones unless you
  tick the other type; the Waypoints tab shows both.
- Every waypoint has a **SUB**: what kind of place it is. It sets the
  waypoint's icon on the star map and the height map. The built-in kinds
  are Space Station, Spaceport, City, Village, Building, Tower, Turret,
  Landing Pad, Wreck, Ruin, Summit, Jump Point, Town Hall, Radio Dish, Cargo
  Elevator, Shop, Cave, Minable, Settlement, Forward Operating Base (FOB),
  Planetary Alignment Facility (PAF), Orbital Laser Platform (OLP), PAF
  Bunker, Ground Race Track, Crash Site and Derelict Ship, each with its own
  icon. Add, rename and delete them under **SUB categories** in Settings >
  Waypoints: a SUB you add takes any of the icons (or the plain pin), a rename or
  delete carries over to the waypoints with it (a delete asks first, and
  leaves them with no SUB), and **Restore built-ins** adds back any built-in
  one you deleted. The list is kept in `subtypes.json`; a SUB on an imported
  waypoint that you do not have is added to it. A waypoint with no SUB
  (`none`) keeps the plain pin. It is meant for POI waypoints, but survey
  ones can have it too.
- Every waypoint has a **QT** yes/no: whether you can quantum travel to it.
  New and older waypoints start as **yes** in deep space (stations, jump
  points) and **no** on a planet or moon; set it by hand on cities and
  outposts you can jump to. It changes the route, see below.
- A waypoint can be made **Private** (yes/no, no to start with): a private
  waypoint is left out when you copy or export several, and asks first
  when it is the only one you picked (see
  [Sharing](#sharing-waypoints-and-reports)). Set it in the main window's
  **Edit...** window, or in the Waypoints tab's right-click menu.
- A waypoint can also be marked **Share to Discord** (no to start with), to
  post it to your org's Discord channels (see
  [Marking items private or to share](#marking-items-private-or-to-share)).
  A private waypoint cannot be: ticking Private clears and greys it.
- Set SUB and QT with **EDIT** in the panel (just after saving, in game) or in
  the main window's Waypoints tab.

### Navigating to a waypoint

Select a waypoint and press **TARGET**. The target block then shows:

| line | meaning |
|---|---|
| `VIA ...` | for a target with QT no: where to quantum to, how far it is over the ground from there, and the bearing to fly. It is the nearest of the QT yes waypoints on that body and its six orbital markers. No bearing is given from a polar OM. |
| `QT straight to it` | the target has QT yes: jump to it directly. |
| `DIST` | distance over the surface, and straight-line distance |
| `BRG` | compass bearing to the target (000 = north) |
| `HDG` / `turn` | your direction of travel and how far to turn LEFT or RIGHT. Appears once you have moved 20 m. |
| `ALT` | how much higher or lower the target is than you |

The compass arrow beside it shows the same turn: green on course, amber off it, red well off.

The `VIA` line is shown even without a position fix, so you can plan the
jump from orbit. Distance and bearing only work while you are on the same body
as the target. Once you have jumped, `DIST` and `BRG` guide you over the
ground to the target. The height map draws that overland leg as a dashed
magenta line from the `QT` point to the target.

A deep-space target with QT no shows `VIA` the nearest QT yes deep-space
waypoint in the same system and the straight-line distance from it.
A target in orbit has no `VIA` line: you fly to it directly.

If left and right feel reversed, set `"mirror": true` in the settings.

### Orbital markers

Each planet and moon has six orbital markers at fixed points:

| marker | where |
|---|---|
| OM-1 / OM-2 | north pole / south pole |
| OM-5 / OM-3 / OM-6 / OM-4 | equator at longitude 0, +90, 180, -90 |

The program works out which one is closest to any waypoint from its
coordinates, so you know which OM to jump to.

### Deep-space waypoints

Far from any body, the program switches to the **system-wide** position the
HUD also prints, so you can mark a spot between planets (a parked ship, a
wreck, a jump point). A deep-space waypoint has no latitude, longitude or
bearing; the target block shows the straight-line distance (`DIST 61.91 Mm
direct`). Distances use the game's units: m, km, Mm (megametres), Gm
(gigametres).

To save one, hold still for a moment: out there nothing else can confirm the
reading, so the position must be steady first.

### Body analysis: spin, sun, sunset

Land (or park on a pad), **hold still, look at a dark area**, and press
**ANALYSE**. The program watches how your system-wide position moves as the
body turns, and fits a circle to it. It takes from 30 seconds to about 2
minutes and stops by itself. Do not press STOP early; that ends the run with no
result.

The result is stored per body in `bodies.json` and shown with **REPORT**:

```
hurston  (stanton)  2026-10-05 15:14
Radius   1,000.0 km   diameter 2,000.0 km
Spin     2h 29m per turn  (0.04019 deg/s)
         +/-0.9% from 2m 32s, 6.2 deg
Axis     0.0 deg off the system z
Star     12.85 Gm, declination -0.0 deg
Here     lat +47.3  lon +17.0
         daylight 1h 14m of 2h 29m
Sun      +23 deg, up
         sets 34m, rises 1h 49m, noon 12m
```

- **Spin** — how long one day on that body lasts
- **Sun** — the sun's height above the horizon where you are now, and the time
  until sunset, sunrise and noon, live
- **Check** — appears if the result looks doubtful

Each body only needs to be analysed once. This repository ships with
`bodies.json` already holding **Hurston, Crusader, ArcCorp, microTech and
Clio**, so the sun figures work there straight away.

After a run, **KEEP** closes the report (the result is already saved) and
**DISCARD** throws the new result away and puts back the old one.

Results can be:

| result | meaning |
|---|---|
| rotating | normal: the spin was measured |
| static | nothing moved in two minutes: the body does not turn |
| moving | the motion was not a simple spin (bad readings, or the body also moves) |
| inconclusive | not enough good readings; nothing is saved |

Sunset is when the **centre** of the sun crosses the horizon; the top edge
disappears a little later.

### Places in space and station info

Press **ANALYSE** while parked or docked in space (more than 100 km above a
body, or out of any body's range). It samples your system position for about a
minute and says whether that place is **fixed** or **moving** in the system.

Use the **label** drop-down in the report to say what it is: planet, moon,
orbital station, Lagrange station, jump point, mining base, PIO, other.

Use the **station** drop-down to link a station's details from the
[UEX Corp](https://uexcorp.space) community database: faction, armistice zone,
landing pad sizes and services (refinery, repair, refuel, clinic, shops, trade,
habs, cargo). The station list is downloaded once a week and cached in
`stations.json`; this is the only thing the program fetches from the internet.

### Main window: star map, waypoints, reports

Next to the overlay a normal window opens, with a taskbar entry. Closing it
quits the program.

- **Background**: one picture behind the whole window (a toned-down
  starfield unless you pick another in Settings > Other); the tabs, maps and
  buttons sit on top of it.
- The **menu** button, round with three lines at the top left: while the
  menu is open its lines are struck through, and a click hides the tabs and
  the side panels (Star map and Height map menus, the Maps tab's list and
  options), leaving only the open tab's map or list (the star map stays
  exactly as it is: its menu lies over it); a click on the plain
  lines brings them back. Kept for the next start. Hidden while Settings is
  open, it goes back to the tab you opened Settings from. The tabs are on
  the same row, to its right: Star map, Height map, Maps, Waypoints,
  Reports, Surveys, Settings.
- **Pop-ups** (Edit..., questions, names to type) are boxes with their
  title on top: drag one by its title; its **x**, **CANCEL** or **Esc**
  closes it. **Right-click menus** are such boxes too, titled with what you
  clicked; a pick, **Esc** or a click elsewhere closes them.
- **Full screen**, the round button with the outward arrows at the top
  right: no title bar or borders, on the screen the window is on. Leave it
  with the same button (its arrows then point inward), **Esc** or **F11**.
  Status messages show just left of it.
- Hover over any round button for what it does.
- **HUD overlay** and **follow me** switches, in Settings > Other: hide or
  show the in-game pin and panel, and keep the maps on you. Both are kept
  for the next start.
- **Height map** and **Maps** left menus fold the same way: the Height
  map's Body, Info, Show, Map and Key; the Maps tab's list (Maps) and, for
  the map picked, Map, Surveys shown, Also shown, Legend, Compass and Notes.
- **Star map** left menu: the panel's sections too (Location with
  **REPORT**, Target, Survey, Analysis, Waypoints with **SAVE**, **TARGET**,
  **EDIT**, **DELETE**), for a second screen without the HUD. Each is a
  pill at the top left, over the map; click it to open it into a box under
  its title, and again to fold it. The map never moves or zooms as they
  open and close: a box may cover its left side, so drag the map aside if
  you need that part. **SURVEY** opens its choices as buttons inside the
  Survey box; pick one, or click **SURVEY** again to put them away.
- **Star map**: pick Stanton, Pyro or Nyx. The star is at the centre; planets
  are placed where ANALYSE measured them, deep-space waypoints where they were
  saved. Moons and places in space close to a body are left to that body's
  view (see **Around a planet**), unless the body has no place on the map yet.
  It opens zoomed in as far as it can with every waypoint
  shown, and every body that has one, in view. Drag to rotate, mouse wheel to
  zoom; the round **default view** button (circular arrow, at the far top
  right, shown only on the star map) puts the view back as it started.
  Point at the **?** at the bottom right for how to work the map. The
  **POI waypoints** and **Survey waypoints** switches pick which types are
  shown; only POI at first, and Survey only in a planet's or moon's view.
  Click a planet or moon
  to open it: its waypoints are shown on the globe, stations at their real
  height above it. A drag turns the globe less the closer you are zoomed in
  (how much less: Settings > Star map). Bodies with waypoints that have not
  been analysed yet are listed on the left and open the same way.
- **Waypoints** (in the left menu): the waypoints of the system you are in
  (every system while it is not known), under the body they belong to or
  **deep-space**, whichever view is open. Names only; a long one ends in
  "...". Type in **Search** to narrow it to names holding that text (any
  case). Click one to select it; right-click it for its menu.
- **Around a planet**: the opened planet also shows its analysed moons and the
  places in space near it (stations, bases), in their true direction, with the
  real distance in the label. Distances beyond the globe are pulled in so
  everything fits; the globe itself is to scale and turned to how it stands
  right now, so surface waypoints sit right against the moons. Moons not yet
  analysed are listed on the left. A deep-space waypoint is shown around the
  nearest body within 1,000 Mm, and not on the system map; to choose by hand,
  set **Shown around** in its **Edit...** window (e.g. a Lagrange station that
  sits far from its planet, or **none** to keep it on the system map). From a
  moon, the back button goes to its planet.
  Clicking a pin on the ground opens it on the height map, whose **back to
  star map** button returns to this view; any other pin, such as a station in
  orbit, opens in the Waypoints tab. Right-click it, or a planet
  or moon, for its menu (see [Right-click menus](#right-click-menus)).
- **View from an orbital marker**: with a planet or moon open, the **OM-1** to
  **OM-6** buttons at the top right look down on it from above that marker, at
  the zoom you have set (OM-1 north pole, OM-2 south pole, OM-3/OM-4 equator at
  longitude +90/-90, OM-5/OM-6 at 0/180). The view stays over the marker as
  the planet turns, until you drag it.
- **Waypoints**: every waypoint in a table. Right-click a row for its menu:
  show it on the maps, **Rename...**, **Delete...** (asks first), and
  **Edit...** for a window with all of it: name, **SUB**, **QT**,
  **Private**, **Share to Discord**, note, and
  for deep space **Shown around**; **OK** saves them together, **X** or
  Escape leaves it as it was.
  Names need not be unique: any number of waypoints can be called Cave.
  The app tells them apart by a hidden `id` each one carries in
  `waypoints.json`, given to older waypoints the first time it loads.
  Filter by system, body and type (all, POI or Survey), and type in
  **Search** to narrow the list to names holding that text (any case) as you
  type. Click a column's heading to sort by it, again to sort the other way.
  Copy and export them from the same menu, import them in Settings > Waypoints;
  see [Sharing](#sharing-waypoints-and-reports).
- **Reports**: every analysis result, with your own notes saved alongside it
  in `bodies.json`. A new ANALYSE run of the same place keeps the notes.
  Notes are saved as you type (a second after you stop, or at once when you
  pick another report); with none or several reports selected the notes box
  is closed. The list shows each place's **NAME** (a place in space takes the name of
  the waypoint saved there, within 20 km), **TYPE** (planet, moon,
  Lagrange station, jump point, orbital station...), **SYSTEM**, **KIND**
  (rotating, fixed, moving), **COORDINATES** in the system frame in Mm
  (1,000 km; a body's centre, a place where it was analysed), the date
  **ANALYSED**, and **PRIVATE** and **DISCORD** (see
  [Marking items private or to share](#marking-items-private-or-to-share));
  the report beside it has the full figures. Click a column's heading to
  sort by it.
  Copy and export them the same way; import them in Settings > Reports.
  **Delete...** in the same
  right-click menu takes the selected reports out, with their notes, once
  asked: a planet or moon goes back to not analysed (off the star map until
  you ANALYSE it again); its waypoints stay. Deleted by mistake? **Restore
  deleted reports...** in Settings > Reports lists, by name, every report
  still in the backups of `bodies.json` (its last 30 saves) that is gone
  now; pick and **RESTORE** to put them back as they were, notes and all.
- **Surveys**: every survey kept: each trace (railway, waterway, a line,
  lake, sea, building, an area) with its label, body, start, points and
  length, and each
  body's **height map** with its cells. Every height survey on a body adds
  to that one map (a cell does not remember which survey measured it), so
  a height map is kept and deleted whole. **PRIVATE** and **DISCORD** show
  how each is marked; click a column's heading to sort by it. Right-click a
  row: a trace has
  **Show on height map** (centred on it, its layer switched on), a
  building also **Show details**, **Rename...** and **Draw as walked** /
  **Draw squared**, a line or an area **Rename...**; a height map has its
  body's menu. Select two or more lakes, seas or waterways and pick
  **Merge...** to make them one: they must be of one kind, on one body,
  and each overlap one of the others (a lake's or sea's point in the
  other's water, waterways crossing or within their widths). The first by
  name is kept; where levels differ you are asked which to keep. The others
  are deleted as Delete does, but the kept one stays merged.
  **Delete...** works on every selected row, once asked; a
  trace or height survey still running is not deleted. Pick one trace
  and the **Notes** box under the list shows its notes, to read or write
  (what it is like there: cover, ground, ...); they are saved as you type
  and printed with any map that shows it. Merged traces keep all their
  notes. Deleted ones come
  back from **Restore deleted surveys...** in Settings > Survey, while they
  are in the backups of `traces.json` and `heightmap.json` (their last 30
  saves each; the height map is saved every 2 minutes while surveying, so
  that is about an hour of surveying). A trace whose name has been given
  out again comes back under the next free one.
- **Maps**: maps of part of a body's height map, kept to print (see
  [Maps to print](#maps-to-print)): the list by body, searchable, the
  pages as they print, and each map's options.
- **Settings**, a tab per section:
  - **Star map**: how much slower a planet's or moon's view turns when
    zoomed in (0: the same at every zoom; 1, the default: the ground under
    the mouse keeps pace with it).
  - **Height map**: what each of its switches starts as. A change is made
    on the height map at once too; **Reset to shipped** puts them all back.
    **Layers**: where each kind of survey is drawn, level 3 at the bottom
    to 6 on top (water 3, lines 4, areas 5, buildings 6 as shipped), and
    how solid the height map, water, areas and buildings are (opacity %).
    The grey of unmeasured ground is always at the bottom, the height map
    on level 2 and the waypoints on top; lines are always solid.
    **Restore deleted maps...** puts back maps still in the backups of
    `maps.json`.
  - **Waypoints**: **Names**: the colour of waypoint names on the star
    map and on the height map (white, black, red, yellow, blue, green),
    with a sample on each map's ground. **Import waypoints...** for a file
    someone shared,
    **Restore deleted waypoints...** (deleted ones still in the backups of
    `waypoints.json`, by name, put back as they were), and the **SUB
    categories** (see above).
  - **Reports**: **Import reports...** for a file someone shared, and
    **Restore deleted reports...** (see Reports above).
  - **Survey**: **Restore deleted surveys...** (see Surveys above), and
    every kind of survey (height survey and its patterns,
    railway, lake, sea, waterway, lines, building, areas), what each does
    and records,
    and the limits it drops misreads by. Four can be set here, from the
    next survey on: **Record below** (`survey_max_height_m`), the lake's
    and sea's **Water below camera** (`water_below_cam_m`), a new
    waterway's **Width** (`waterway_width_m`) and a new building's **Wall
    offset** (`building_wall_offset_m`).
  - **Other**:
    - **Find HUD text** looks on every screen for the game's HUD text and
      reads it from there from then on; the overlay moves to that screen
      too. Press it, then switch to the game: it keeps looking for 30
      seconds, and says what most likely stopped it if it finds nothing.
      The area it finds also holds the HUD text when the session QR code
      (`r_DisplaySessionInfo`, mostly on PTU) is switched on or off later.
    - **Write a diagnostic log** switches `session.log` on and off at once;
      **Open log folder** shows where it is.
    - **Background** picks the picture behind the main window, or
      **(none)** for the plain dark colour; in use at once. **Open folder**
      opens `backgrounds` in `%LocalAppData%\SC Locator`: put your own
      pictures there (`.png`, `.jpg`, `.jpeg`, `.bmp`, `.webp`). Every
      picture is dimmed and greyed so it does not compete with the maps.
    - The version you have, and updates (see Updates above).

Sizes on the system map are not to scale (a planet would be smaller than a
pixel); positions are.

The window's text follows the Windows scale (Settings > Display > Scale) of
the screen it is on, so on a small second screen raise that screen's scale
to make the text bigger. Drag the window to another screen and its text
resizes within a second. The overlay keeps the size it starts with.

### Right-click menus

Each kind of thing has one menu, the same wherever you right-click it. An
entry that does not apply is left out, and so is the one for the tab you
are already on.

| Right-click | Where | Menu |
|---|---|---|
| a **waypoint** (POI, survey, deep space) | its pin on the star map or height map, its row in Waypoints | **Show details**, **Centre** (star map, in its planet's or moon's view: turns it to the middle, so the wheel zooms straight in on it; not for deep space), **Show on star map**, **Show on height map** (on the ground of a planet or moon: not in deep space, nor a station in orbit over 100 km up), **Show in Waypoints**, **Rename...**, **Edit...** (name, SUB, QT, Private, Share to Discord, note, and Shown around in deep space), **Delete...** |
| a **planet or moon** | its globe on the star map (in its own view, anywhere on it), a body in the list on the left, the ground of the height map, its row in Reports | **Show details**, **Open on star map**, **Show on height map** (if surveyed or traced), **Show report** (if analysed), **Show waypoints** |
| a **POI in the list** | left of the star map | **Show on star map**, **Show info**, **Show in waypoints**, **Show in reports** (the report made at it, or of the body it is on, if there is one) |
| a **building** | the height map | **Show details**, **Rename...** |

**Show details** opens a small window by the pointer: for a waypoint what
Copy gives plus the nearest orbital marker, how far it is from you (on the
same body, or in the same system for deep space) and when it was saved; for
a planet or moon its analysis report, or what is known if it has none, with
its waypoints, surveyed cells and traces; for a building its size, area,
corners, wall direction and the walk it came from. **CLOSE** or Escape
closes it. In Waypoints and Reports, Copy and Export... follow the menu.

### Sharing waypoints and reports

In the **Waypoints** and **Reports** tabs, Ctrl-click or Shift-click to
select several rows, then right-click one of them:

- **Copy** puts them on the clipboard, ready to paste into Discord. A
  waypoint becomes a few readable lines (name, type, system and body,
  latitude/longitude, height, note); a report is pasted in a code block so its
  columns stay lined up, with your notes below it. Private waypoints and
  reports are left out, as for Export.
- **Export...** saves them to a file you choose, in the same format as
  `waypoints.json` or `bodies.json`. Send that file to a friend. Private
  ones are left out (it says how many); if all you picked are private,
  nothing is written.

To share one private waypoint or report with someone you choose, pick that
one on its own: **Copy** and **Export...** then ask "… is a private
waypoint (or report). Copy (or Export) it anyway?", and **OK** shares it;
**Cancel** does not.

### Marking items private or to share

Waypoints, reports, surveys (traces and height maps) and maps can each be
marked **Private** and **Share to Discord**, both off to start with. The
share mark says what **Publish new** posts (see
[Discord settings](#discord-settings)). A private item is never shared:
making one private takes its share mark off.

- **Waypoints**, **Reports** and **Surveys**: select one or more rows and
  right-click. The menu offers what would change something for the rows
  picked: **Make private** / **Make not private**, and **Share to Discord**
  (the private ones are left out, and it says how many) / **Stop sharing to
  Discord**. With every row picked private, Share to Discord is greyed out.
  A waypoint's **Edit...** window has both as ticks too.
- **Maps**: the map picked has **Private - never shared** and **Share to
  Discord** ticks in its **Map** box. Export PDF... is not affected.

Merging traces with a private one among them makes the merged trace
private. Reports imported from a file come in neither private nor shared.

### Discord settings

**Settings > Discord** is where sharing is set up, where items are posted
and where what others shared is taken in. Your org's admin sets up the
channels and the bot once: see [DISCORD-SETUP.md](DISCORD-SETUP.md); they
then give you the webhook URLs and the read token.

- **Channels**: a webhook URL for each of the org's four share channels
  (Waypoints, Surveys, Reports, Maps), from the channel's settings >
  Integrations > Webhooks > Copy Webhook URL; and in **Links**, the link
  to the channel where members post their link codes (right-click it >
  Copy Link).
- **Read token**: the token of a bot that can only read the share channels
  (View Channel, Read Message History, and Message Content intent on). It
  does not need to be running.
- **Link account**: makes your link code and copies it. Post it from your
  own Discord account in the link channel and keep that message; it is
  how others know what you share is yours.
- **Allow list** and **Blacklist**: Discord user ids, one to a line, a name
  after the id if you like. An empty allow list lets everyone linked in;
  the blacklist wins.
- **Test connection**: tries each webhook and the token, whether each
  channel can be read, and whether your link code is there. While it
  runs, how much is done (0 to 100%) and the step it is on show beside
  the button.
- **Publish new**: posts every item marked Share to Discord that has not
  gone yet, or has changed since (posted again as an update), one post
  each, in its kind's channel. **Share all...** posts every one of them
  again. It runs in the background and lists at the end each item that
  went (an update marked so) and what did not. Each post carries the item
  in a file, signed with your
  key, and a few lines for people to read.
- **Import...**: reads the channels and lists what others shared, by
  group: **New**, **Updates** (of something you took in before), **Clash
  with yours**, **Skipped before**, **Already have**, **Errors** (not
  signed by a linked member, or not a sound item), **Blacklisted** and
  **Not on the allow list**. Pick rows, or a group's row for all of it, and
  **Take in** or **Skip**; **Details** shows what a post holds.
  - A clash is asked about one by one: **Yes** takes it in as well (a
    survey or map with a name you have gets the sharer's name after it),
    **No** skips it, **Replace** puts it in place of yours. A report for a
    place you have a report for can only be replaced.
  - An update goes in place of the one it came in as, keeping your
    Private mark. Something skipped is not offered again until its sharer
    changes it. Which version is newest goes by the time its sharer
    posted it, so an old post put up again cannot take you back.
  - Only posts made by **Publish new** come in. Text or files pasted into
    the channels by hand are passed over.
  - A shared height map is merged into yours: the cells you have not
    measured are added, and yours are kept where both have one.
  - What comes in says who shared it and cannot be shared on: Share to
    Discord is greyed out for it.

**Taking items off Discord.** When you **Stop sharing** something, or make
it **Private** (in a right-click menu, **Edit...** or a map's ticks), and
it was posted, you are asked whether to remove the posts too. **Remove**
deletes every version you posted of it, a small window counting the
posts as they go, and then says what was deleted; members who already
took it in keep their copies. A post made through a webhook the admin has since
replaced cannot be deleted by the new one: you are told, and can delete it
by hand in Discord. Deleting an item does not remove its posts: stop
sharing it first.

Everything is saved as you type: the webhooks and token in
`discord.json`, which is never put in a backup, and the rest (your key,
the link channel, the lists, what you posted and took in) in
`discord-id.json`, which is.

**Import waypoints...** (in Settings > Waypoints) and **Import reports...**
(in Settings > Reports) read a file someone sent you. Each record is checked first:

- Records missing a field they need, or with a field that makes no sense,
  are skipped. The rest are imported, and a summary at the end lists what was
  added, replaced, left out, and skipped with the reason.
- Imported records get the import date and time, and their note starts with
  `Imported on : <date>`, followed by the sender's own note.
- A **waypoint** within 1,000 m of one of yours on the same body (in the
  same system for deep space) shows both in full and asks: **Yes** adds it
  as well, **No** leaves it out, **Replace** puts it in place of the nearest
  of yours. Sharing a name with one of yours is no clash: names repeat.
- A **report** for a body you already have a report for offers only **No**
  (keep yours) or **Replace** (take theirs): one report is kept per body. A
  place in space within 20 km of one of yours (the distance at which the app
  treats two places as the same) asks Yes / No / Replace.
- Tick **apply to all remaining conflicts** to use the same answer for the
  rest of that file.

Replacing a body's report changes the sun times and where the star map
places that body, as they come from it.

### Survey mode: your own height map

Press **SURVEY** in the panel and fly or walk: every frame where the HUD's
ground height reads cleanly records the height of the ground under you into a
grid of cells about 100 m across (70-100 m, depending on where on the body).
Press **END SURVEY** to stop; the map is saved then, and every 2 minutes while
surveying. While it runs, the panel shows a survey block: the cells
surveyed on this body, the height below which it records, and a reminder of
how far apart samples land at 20, 30, 100 and 200 m/s.

The first spot a survey records on a body gets a waypoint, `survey-001`,
`survey-002` and so on, with the note "start of a survey", so every surveyed
area can be found again from **Go to** in the Height map tab. Rename or delete
it like any other waypoint. A survey that starts within 5 km of a survey
waypoint, renamed or not, adds no new one. These are **Survey** waypoints: the
height map and the star map show them when you tick **Survey waypoints**.

- Works in flight too: the HUD reports the ground under you, not your own
  height. Nothing is recorded more than 5 km over the reference sphere
  (`survey_max_height_m`): higher up the ground height mostly cannot be read
  (on microTech, not at all between 7 and 15 km), so survey low. Stations
  and orbits never touch the map. A sample whose position jumped faster than
  3 km/s since the last checked one (a misread digit or sign) is dropped too.
- A cell measured more than once keeps the average.
- For a map with no gaps, keep your samples under about 70 m apart. A frame
  comes every 1.5-2 seconds and some are dropped, so measured at Harper's
  Point 30 m/s still gave ~90 m and left small gaps. Just under 20 m/s gave
  ~35 m and an almost unbroken line; fly that, with flight lines 70 m apart.
- **Star map**, a planet open: the globe is drawn as a mesh. Tiles you have
  surveyed are coloured by height and raised (**relief x** at the top right
  sets by how much; real relief is invisible at globe size); the rest is grey.
  Each tile covers tens of km, so the globe shows where you have been.
- **Height map** tab: the ground around you at full detail, coloured by
  height from green through tan to white. Grey is ground nobody measured. It
  follows you while **follow me** is ticked; drag to move, wheel to zoom (0.4 m
  to 800 m a pixel). Switches on the left turn each layer on or off. All
  start on except **Survey samples**, **Survey pattern**, **Survey
  waypoints** and **POI heights**; change how each starts in Settings >
  Height map:
  - **Filled relief**: the ground between your flight lines filled in and
    shaded as if lit from the upper left. It only reaches 400 m from a
    measured cell, and it is a guess between lines, not measured ground.
  - **Survey samples**: the cells you measured, as coloured squares.
  - **Height lines**: contour lines, every fifth thicker and labelled with its
    height in metres.
  - **Survey pattern**: the square course, dashed (see below).
  - **POI waypoints** / **Survey waypoints**: your waypoints on that body of
    each type, each with the ground height where it was saved.
  - **POI heights**: the ground height after each POI's name; untick it
    to show POI names only. Survey waypoints keep theirs.
  - **Waypoint names**: untick to show waypoints by their icons only
    (heights still show where they are on).
  - **Map frames** (off at first): the dashed frame and name of each map
    of this body (see [Maps to print](#maps-to-print)).

  **Back to star map** opens the body on the star map.
  A **Go to** list (A to Z) centres the map on a waypoint of the types shown.
  How the surveys lie over each other and how solid they are is set in
  Settings > Height map > Layers. **New map...** makes a map to print of
  the view (see [Maps to print](#maps-to-print)).

#### Flying a pattern

Pressing **SURVEY** asks which pattern to fly: free fly, or an expanding
square with lines 500 m or 1000 m apart. The square starts at the waypoint you
have targeted and winds out clockwise; every leg is due north, east, south or
west, so it can be flown on the ship's compass alone. The panel shows the two
lines to fly by, a heading to steer back onto the line, the speed to fly the
leg at, and a turn warning before each corner. It never ends by itself: end
the survey when the area is big enough. The square is saved at every corner,
and the next **SURVEY** offers to resume it at the leg you stopped on or to
skip ahead past the legs already flown.

#### Lines and areas

Besides the height survey, **SURVEY** offers two menus of traces, which
record where you go rather than heights:

- **trace a line**: something the line itself says: railway, waterway,
  road, trail or path, border, hostile border, restricted line, pipeline,
  power line or cable. Fly, ride or drive from one end to the other and
  press **END TRACE**.
- **survey an area**: something about what is inside: lake, sea,
  building, built-up area, hostile area, swamp, restricted zone, landing
  zone. Go all the way round and back to where you started.

The last trace you started can be picked up again: see **Resuming a
survey** below.

#### Tracing a railway

**SURVEY** > **trace a line** > **railway** records a line instead of heights: fly (or
ride the train) along a track and every fix adds a point to it, `railway-001`,
`railway-002` and so on. Height does not matter, only where you go; fly right
over the track at about 30 m/s for a point every ~60 m. The panel shows the
length so far and why a fix added nothing, if it did not. Press **END TRACE**
at the end of the track; it is saved then and every 30 s while tracing. A
trace of one point is dropped.

The height map draws railways with the topographic map symbol for a standard
gauge railroad, multiple track: two black lines with ticks across them
(switch **Railways**). A body you have only traced on shows up in the
height map's body list too.

#### Surveying a lake

**SURVEY** > **survey an area** > **lake** maps a lake from the route you fly round it:

1. Get as low over the water as you can and pick **lake**. The first
   fix sets the lake's level: your camera's height, less 2 m
   (`water_below_cam_m`). The HUD cannot give it: over a lake its ground
   height is neither the bed nor the surface.
2. Climb to a safe height, fly to the shore and follow the waterline all
   the way round.
3. Press **END LAKE**. Everything between where you started and the route
   you flew is water.

The height map draws it flat light blue with a blue shore line and its
level, as on a paper map (switch **Lakes**); heights measured inside a lake
are left out of its height lines and shading. Start somewhere you can see
the whole shore you will follow across the water: a headland the start
cannot see past is counted as water. Lakes that overlap merge, so a big one
can be done in parts, `lake-001`, `lake-002` and so on, and merged into
one in the Surveys tab. A **sea** (**survey an area** > **sea**) is a lake
too big to skim slowly: the same level and water, flown faster.

#### Surveying a waterway

**SURVEY** > **trace a line** > **waterway** maps a river or canal: fly to one end,
pick it, fly along the middle of the water and press **END TRACE** at the
other end. Keep under 200 m/s: a fix that moved faster is taken for a
misread and dropped. The height map draws it as water, to scale,
`waterway_width_m` wide (30 m unless you change it in Settings > Survey) and never thinner than
2 px; one that runs into a lake joins it. Each waterway keeps the width it
was started with, as `width_m` in `traces.json`, so one can be corrected
there.

#### Drawing lines: roads, borders and more

**SURVEY** > **trace a line** > **road**, **trail or path**, **border**,
**hostile border**, **restricted line**, **pipeline** or **power line or
cable** records a line like a railway: fly, ride or drive along it and
press **END TRACE** at the end. A **name** field then opens, as for a
building (below): call it what it is, such as "Nine Tails camp". Each kind
is drawn its own way on the height map (switch **Roads, borders,
lines**), its name beside its middle:

| kind | drawn as |
|---|---|
| road | solid, brown |
| trail or path | dashes, brown |
| border | dash dot, black |
| hostile border | solid red with ticks on your left as you flew it: fly it with the hostile side on your left |
| restricted line | dash plus, red |
| pipeline | dash dot dot, grey |
| power line or cable | dots, grey |

#### Surveying an area: hostile areas, swamps and more

**SURVEY** > **survey an area** > **built-up area**, **hostile area**,
**swamp**, **restricted zone** or **landing zone**: fly along its border all
the way round, back to where you started. The overlay shows **AREA** and
the button **END AREA**; once you have been more than 300 m away and come
back within 300 m of the start it says **BACK AT THE START**. Press **END
AREA**: it closes back to the start (a lap flown on past it is cut where you
came closest), and a **name** field opens. The height map (switch **Hostile
areas, swamps, zones**) draws it from its third point on:

| kind | drawn as |
|---|---|
| built-up area | grey wash, thin outline |
| hostile area | light red wash, red border with its ticks pointing in |
| swamp | light green wash with marsh tufts, green dashed border |
| restricted zone | red dash plus border, no wash |
| landing zone | blue dashed border, no wash |

The washes are see-through, so the ground and height lines still show.

#### Surveying a building

**SURVEY** > **survey an area** > **building** records a walk round a building, a point
every metre, as `building-001`, `building-002` and so on. Walk in **first
person** (in third person the HUD gives the camera's position, behind you),
close along the wall, all the way round and into every corner, then press
**END BUILDING**. Fixes that moved faster than 8 m/s since the last point
(judged over at most 4 s, so standing still does not loosen it) are dropped
as misreads. If five fixes in a row are dropped the overlay says **LOST
TRACK**: keep walking. As soon as two dropped fixes agree with each other
(and the first could have been reached at walking speed since the last
point) the trace picks up there again and says **rejoined after N dropped
fixes**; a slow frame read while you walked on 40 m used to lose the whole
walk. This works for every kind of trace. Once you are back where you
started the overlay says **BACK AT THE START**: press **END BUILDING**
then. A walk that goes on round past its start is cut where it got back
there, so the extra does no harm, but it is kept in `traces.json`.

After **END BUILDING** a **name** field opens: type what the building is,
or pick a name given before from the **▼** list, and press **OK** or Enter.
Names need not be unique (there is a Mining Control at every mining area);
`building-001` stays its own. **X** or Escape leaves it unnamed. The name is
kept as `label` in `traces.json`. On the height map it is printed on the
building where it fits inside the walls; where it does not, it shows next
to the pointer while the pointer is over the building. Right-click a
building on the height map and pick **Rename...** to change its name: type
one or pick one given before, **OK** or Enter; **CLEAR** removes it; **X**
or Escape leaves it as it was. Right-clicking a waypoint's pin there renames
the waypoint the same way (a waypoint always keeps a name, so no CLEAR).

The height map draws it squared off, tan with a dark outline as on a paper
map (switch **Buildings**; zoom right in, down to 0.4 m a pixel, to see the
detail): only right angles, turned to the building's walls, with steps
under 2 m smoothed out. The outline is pulled in `building_wall_offset_m`
(0.5 m unless you change it) from where you walked. Each building keeps the
offset it was started with, as `offset_m` in `traces.json`, so one can be
corrected there. The walk itself is kept as walked, so it can be squared
again if the method changes. Expect it right to about a metre.

A building with arms and walls at many angles squares badly. Right-click
it (on the height map or in the Surveys tab) and pick **Draw as walked**:
the outline is then the walk itself, wobbles under 3 m smoothed out and
every angle kept (not pulled in by the offset). **Draw squared** puts it
back. The choice is kept as `shape` in `traces.json`, and **Show details**
gives the area of the shape drawn.

#### Resuming a survey

**SURVEY** offers **resume** and the name of the trace you started last,
under the two trace menus: a building you had to stop, say. Nothing is
added until you are back near where it ended: until then the overlay says
**walk back to where it ended** and how far, and those fixes do not count
towards LOST TRACK. Then carry on and press END as usual; a trace that
already has a name is not asked again. **CANCEL** on a resumed trace takes
it back to the points it had, rather than throwing it away.

### Maps to print

A map is a part of a body's height map kept to print on A4 portrait: where
it is, how big, and how it is drawn. No picture is kept: it is drawn from
your surveys and waypoints as they are each time, so what you add later
shows on it by itself. Maps are kept in `maps.json`.

- **Making one**: on the height map, **New map...** asks for a name and
  takes the view as it is, with your switches. Then a green A4 frame stays
  in the middle of the window with the ground outside it dimmed: drag and
  zoom the ground under it (the wheel in finer steps than usual) and
  **Save** (or **Cancel**). **Map frames** on the height map shows every
  map of the body.
- **The Maps tab**: on the left the maps, by body, with **Search** (name,
  body or notes) and a **Body** filter. In the middle the pages as they
  print, a switch a page. On the right:
  - **Map**: its name (type to rename), size and dates, **Print in**
    colour or black and white, **Reposition on height map** (frame it
    again there; Save or Cancel brings you back), **Delete...** (it comes
    back from Settings > Height map while in the backups), **Export
    PDF...** (every page in one A4 PDF at 300 dpi).
  - **Surveys shown**: a tick to show or hide each kind of survey, its
    level and opacity, for this map only.
  - **Also shown**: filled relief, height lines, survey samples, POI and
    survey waypoints, waypoint names.
  - **Legend**: its corner and size in mm. **Renumber waypoints**.
  - **Compass**: a north arrow, on or off, its corner, size and an
    optional white plate. The map is always drawn north up.
  - **Notes**: what the map is for, saved as you type.
- **Page 1**: the name, the system, body and date, the map in a frame with
  the LAT/LON figures round it on white, the scale bar, the scale (1:N),
  the map's centre (LAT/LON) and the contour interval. Unmeasured ground
  prints white. The legend, in its box, lists only what is on the map: the
  waypoints (with names on a line a kind of icon; with names off each
  waypoint gets a number by its icon, kept with the map, and a line), the
  kinds of survey, the height colours and lines.
- **Page 2 on**, if there is anything for it: the legend lines that did not
  fit in its box, the map's notes, **Heights** (a table of the highest and
  lowest ground measured, each waypoint's ground height and each lake's and
  sea's level, highest first, with a profile beside it from the lowest to
  the highest), and the notes of each survey in the frame.
- **Black and white**: the relief a light grey, water a light grey with
  lines across, built-up areas hatched, hostile areas cross-hatched,
  buildings dark grey, icons black; the pages are grey through.

### Automatic backups

Every time `waypoints.json`, `bodies.json`, `heightmap.json`, `traces.json` or
`locator_config.json` is rewritten, the previous version is copied to the `bak/` folder. The last 30
versions of each file are kept. If something goes wrong, copy one back.

---

## The panel, button by button

The panel is in sections: **Location** (with the report on this place),
**Target** (while there is one), **Survey**, **Analysis** and **Waypoints**,
with the status line, **CLOSE** and **QUIT** next to the screen corner the
panel is anchored to. Press a section's title to fold it or open it again.
At a bottom corner a section's title is under what it holds, so it opens
upward and the title stays under the mouse; at a top corner, the other way
round. A section's main button (**REPORT**, **SURVEY**, **ANALYSE**) is in
its title row while the section is open; folded, it shows only its title.
Every section starts folded; one you open or fold stays that way at the
next start, and so does the report shown or hidden (the Star map's left
menu too). **Survey** and **Analysis** also
open by themselves when a survey, trace or analysis starts.

| button | what it does |
|---|---|
| **SAVE** | save a waypoint where you are (same as left-clicking the pin) |
| **TARGET** / **UNTARGET** | navigate to the selected waypoint, or stop |
| **EDIT** | edit the selected waypoint: its name, its **sub** (what kind of place it is) and **QT** (can be jumped to). Press **OK** or Enter; **X** or Escape cancels. |
| **DELETE** | delete the selected waypoint |
| **ANALYSE** / **STOP** | start a body or place analysis |
| **REPORT** / **HIDE** | in the Location title: show or hide the analysis for where you are, beside the location readout |
| **KEEP** / **DISCARD** | in Analysis, after a run: keep its result, or put back the one it replaced |
| **SURVEY** / **END SURVEY** | record the ground's height under you into the height map, or stop and save |
| **END TRACE** | stop tracing a railway (started from the **SURVEY** menu) and save it |
| **END LAKE** | stop surveying a lake (started from the **SURVEY** menu) and save it |
| **END BUILDING** | stop surveying a building (started from the **SURVEY** menu) and save it |
| **CANCEL** | in Survey while tracing: stop and throw the trace away |
| **CLOSE** | collapse the panel back to the pin |
| **QUIT** | exit the program |

- Drag the readout text with the left mouse button to move the panel.
- The panel only takes keyboard focus while you rename; the rest of the time
  your clicks go back to the game.
- Release `F` before typing a name, or the name fills with f's.

---

## Settings (`locator_config.json`)

Created in `%LocalAppData%\SC Locator` on first run. Edit it with any text editor while the
program is closed. The ones you are most likely to change:

| setting | default | meaning |
|---|---|---|
| `monitor` | `1` | which monitor the game is on (1 = primary); Find HUD text sets it |
| `log` | `false` | the diagnostic log; Settings > Other switches it |
| `background` | `"starfield-3840x2160.png"` | the main window's picture, a file name in `backgrounds`, or `"(none)"`; Settings > Other picks it |
| `region` | `[0.60, 0.00, 1.00, 0.28]` | screen area read for the HUD text: left, top, right, bottom as fractions of the screen |
| `overlay_anchor` | `"br"` | corner the pin sits in: `br`, `bl`, `tr`, `tl` |
| `overlay_margin` | `[20, 20]` | distance in pixels from that corner |
| `alpha` | `0.85` | overlay opacity (0 to 1) |
| `mirror` | `false` | swap left/right in the turn hint |
| `interval` | `1.0` | seconds between screen reads |
| `idle_interval` | `5.0` | seconds between checks for the game while it is not running |
| `stale_after` | `3.0` | seconds without a good reading before the fix shows as stale |
| `space_line_m` | `100000` | height (m) above which it says "In Space near …" |
| `survey_max_height_m` | `5000` | height (m) over the reference sphere above which survey records nothing |
| `water_below_cam_m` | `2` | how far (m) below your camera the water is when a lake survey starts |
| `waterway_width_m` | `30` | how wide (m) a new waterway is drawn on the height map |
| `building_wall_offset_m` | `0.5` | how far (m) outside the walls you walk round a building; its outline is pulled in this much |
| `starmap_zoom_slowdown` | `1.0` | how much slower a planet's or moon's view on the star map turns when zoomed in: per pixel, divided by the zoom to this power (also in Settings > Star map) |
| `starmap_ring_width` | `1` | how thick the star map draws its orbit rings, in pixels (also in Settings > Star map) |
| `heightmap_layers` | `{}` | each survey kind's level and opacity on the height map, e.g. `{"building": {"level": 3, "opacity": 60}}`; one not named is as shipped (also in Settings > Height map) |
| `starmap_label_colour` / `heightmap_label_colour` | `"white"` | the colour of waypoint names on each map: white, black, red, yellow, blue or green (also in Settings > Waypoints) |
| `heightmap_switches` | `{}` | what the height map's switches start as, e.g. `{"samples": true}`; one not named starts as shipped (also in Settings > Height map) |
| `min_move` | `20.0` | metres you must move before your heading updates |
| `game_process` | `["starcitizen.exe"]` | process names that count as the game running |
| `read_rows_only` | `true` | read only the HUD rows the locator uses once their layout is known (about twice as fast); `false` reads every row every time |
| `tesseract_cmd` | `null` | path to your own `tesseract.exe`; its `tessdata` folder is used instead of the packed one |

The rest (`scale`, `contrast_*`, `far_line_m`, `default_radius`) tune the OCR
and are best left alone.

Keep the overlay out of the `region` area, or it reads its own text.

---

## Files it creates

All in `%LocalAppData%\SC Locator`:

| file | what |
|---|---|
| `waypoints.json` | your waypoints |
| `bodies.json` | analysis results per body and place |
| `locator_config.json` | settings |
| `stations.json` | cached station list from UEX |
| `heightmap.json` | ground heights from survey mode, per body |
| `survey.json` | the last survey square, to resume it |
| `traces.json` | railways you traced, water and buildings you surveyed |
| `subtypes.json` | your SUB categories and the icon each uses |
| `maps.json` | your maps to print: where each is and how it is drawn |
| `discord.json` | the org's Discord webhooks and read token; not backed up |
| `discord-id.json` | your Discord link key, link channel, lists and share history; backed up |
| `session.log` | the diagnostic log, while it is switched on; not backed up |
| `bak/` | automatic backups of the files above |

To move to a new PC, use **Settings > Backup**. To share waypoints or reports with
a friend, use **Export...** and **Import...** (see
[Sharing](#sharing-waypoints-and-reports)) rather than sending the whole file:
an import checks each record and asks before replacing anything they
already have.

---

## Troubleshooting

**The pin stays amber ("no HUD").** Type `r_DisplayInfo 2` in the game
console. It resets every game restart.

**The pin stays grey.** The game process was not found. If your game exe has a
different name, add it to `game_process`.

**The pin flickers between green and amber, or positions jump.** Bright light
behind the HUD text (sunlit ground, a cockpit lamp) makes it hard to read.
Turn your view toward something darker. This matters most during ANALYSE.

**Never gets a fix at all.** The HUD text may be outside the capture area
(different resolution, ultrawide, game on another monitor). In **Settings >
Other**, press **Find HUD text**, then switch to the game within 30 seconds.
It looks on every screen and reads from where it finds the text. If it finds
nothing it says why: the game is not running, a screen came back black (set
Borderless Window), or no HUD text was seen (`r_DisplayInfo 2`). On a small
screen the HUD text may be too small to read: in tests, text under about
10 pixels high was not found.

**"HUD heights disagree with the position - not saved".** One of the numbers
was misread for that frame; press save again a second later. If it happens on
every frame where the ground is below sea level (frozen seas), update to
v1.0.1 or later.

**The pin turns red: "screen reader stuck".** One step of reading the HUD
(the game check, the screen grab, the OCR read or the update) has taken 15 s
or more. With the diagnostic log on, the log says which step and where in
the code it was; if it says the reader's thread has ended, the error that
ended it is in the log too. Restart the program.

**Nothing appears over the game.** The game must be in Borderless Window.

**"SC Locator is already running".** Another copy is open, possibly hidden.
Close it (or end `sc-locator.exe` in Task Manager). Only one runs at a time,
as two overlays would draw over each other.

**Keyboard shortcuts.** There are none that work in game: Star Citizen's
anti-cheat stops other programs from seeing key presses while the game has
focus. Use the pin with `F` held.

**Reporting a problem.** In **Settings > Other**, switch on **Write a
diagnostic log**, make the problem happen, and attach `session.log` (**Open
log folder** shows it). Switch the log off again afterwards: it keeps
growing while it is on.

---

## Known limitations

- `HDG` is your direction of **travel**, not the way the ship is facing. It is
  wrong while hovering, strafing or reversing.
- The built-in radius table covers **Stanton, Pyro and Nyx I**. Other Nyx
  bodies use the radius the HUD prints, which OCR reads less reliably.
- Distance and bearing to a waypoint only work while you are on the same body.
- The analysis assumes every body spins the same way as the ones measured so
  far. The report's `Check` line warns if a result disagrees.
- On foot in very dark places the fix can drop out. Not yet tested properly.
- Survey mode records whatever the HUD calls the ground. Whether that includes
  buildings and outpost roofs is not yet tested; if it does, they show as
  spikes.
- It depends on the debug HUD's layout. A game patch that changes it can break
  reading until the program is updated.
- Discord sharing: deleting an item does nothing in Discord (stop sharing
  it first to remove its posts), and a shared item is not posted on its
  own when it changes: press **Publish new**.
  If someone copies your link code and you delete yours, their copy takes
  over your posts; keep your code message.

---

## Building from source

Needs Windows, Python 3 (tested on 3.14) and Tesseract. The OCR runs inside
Python through [tesserocr](https://github.com/sirfz/tesserocr); the Tesseract
install supplies only its English language data.

```
winget install UB-Mannheim.TesseractOCR
pip install -r requirements.txt
python sc_locator.py
```

To build the installer (the language data is copied in from the Tesseract
install folder; set `TESSERACT_DIR` if it is not in
`C:\Program Files\Tesseract-OCR`):

```
pip install pyinstaller
winget install JRSoftware.InnoSetup
powershell -NoProfile -ExecutionPolicy Bypass -File build.ps1
```

The result is `dist\sc-locator-setup.exe`, built for the `VERSION` in
`updater.py`. A release must attach it under exactly that name, on a tag that
matches `VERSION`: the update check looks for that file on the latest release.

| file | what |
|---|---|
| `sc_locator.py` | the program: screen capture, OCR, parsing, overlay, waypoints |
| `spin_analysis.py` | maths for the body analysis (circle fit, spin, sun position) |
| `stations.py` | UEX station list download and formatting |
| `updater.py` | the version number, the update check and the installer download |
| `databackup.py` | all data in one zip: backup, restore and wipe |
| `sc_locator.spec` | PyInstaller build recipe |
| `installer/sc-locator.iss` | Inno Setup installer script |
| `build.ps1` | builds the program and the installer |
| `icon.ico` | the program's icon, on the `.exe` and its windows |
| `make_icon.py` | draws `icon.ico` (`python make_icon.py icon.ico`) |
| `bodies.json` | measured analyses for the Stanton bodies |
| `NOTES.md` | detailed development notes: how the HUD behaves, what OCR gets wrong, and why things work the way they do |
| `OCR-PERFORMANCE.md` | the switch to tesserocr and reading only the needed HUD rows, with before/after measurements |

---

## Credits and licences

- SC Locator is released under the [MIT licence](LICENSE).
- The `.exe` contains [Tesseract OCR](https://github.com/tesseract-ocr/tesseract)
  (Apache License 2.0) through [tesserocr](https://github.com/sirfz/tesserocr)
  (MIT), with the English language data from the
  [UB Mannheim Windows build](https://github.com/UB-Mannheim/tesseract/wiki).
  Tesseract's licence is packed in the `.exe` as `tesseract/LICENSE`.
- Station data comes from the [UEX Corp](https://uexcorp.space) community API.
- This is a fan-made tool, not affiliated with or endorsed by Cloud Imperium
  Games. Star Citizen® is a trademark of Cloud Imperium Rights LLC. It only
  reads pixels from your screen, but use it at your own risk.
