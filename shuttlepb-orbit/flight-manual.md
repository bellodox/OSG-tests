# Flight manual given to the crew

Sources: SpaceXpanse Metaverse Simulator user manual (`Doc/SpaceXpanse.txt`) and
`Src/Vessel/ShuttlePB/ShuttlePB.cpp`, commit 3264a944, MIT license (notice at the end).

## Briefing for this ship (ShuttlePB): to orbit, then to the Moon
This is the single-seat ShuttlePB, not the Space Cruiser. The runway take-off in the user manual is for the Space Cruiser.
The ShuttlePB takes off vertically on its hover engine, then uses the main engine.

To orbit:
1. Full of fuel the ship weighs about 12300 N and the hover engine gives 15000 N: it needs more than about `hover` 0.82
   to leave the pad. `hover` 0.6 cannot lift it. Leave the stick alone while on the pad, or the ship can tip over.
2. Climb level on the hover engine first. Then turn east (heading 90), raise the nose and add the main engine.
3. Lower the nose as the air thins, to build level speed.
4. Cut the engines when the peak (`ap_km`) reaches the target height. At the peak, burn `prograde` until the low side
   (`pe_km`) is above 200 km.

To the Moon, from Earth orbit:
1. Burn `prograde` by about 3100 m/s, timed so the ship and the Moon arrive together.
2. Coast for about 3 to 5 days, with small corrections.
3. At the closest point to the Moon, burn `retrograde` by about 800 to 900 m/s to stay in orbit.

## Cockpit controls and instruments
- `main`, `hover` = engine throttles 0..1. `pitch`, `yaw`, `roll` = stick -1..1 (RCS and, in air, elevator and
  ailerons). `rcs_forward`, `rcs_up`, `rcs_right` = small thrusters. `surf` = control surfaces follow the stick.
- Autopilot buttons: `killrot` stops rotation, `level` holds the horizon, `prograde`/`retrograde` point along/against
  the orbital velocity, `normal`/`antinormal` across the orbit plane, `holdalt` holds height with the hover engine.
- Heading 90 is east. Pitch is the nose above the horizon.
- `ap_km` is apoapsis altitude (ApA), `pe_km` periapsis altitude (PeA), `apt_s` seconds to apoapsis (ApT).
- `warp` = time acceleration: refused with an engine or the stick on, and in the air; at most 10 while rotating.
- `veast`, `vnorth`: ground speed with direction, m/s. Negative `veast` is westward. `hspeed` is size only.
- Main engine pushes along the nose. Hover engine pushes along ship up, so nose-up pitch tilts it backward and
  nose-down pitch tilts it forward.

## ShuttlePB (from its source)
- Empty 500 kg, fuel 750 kg, main engine 30000 N along the nose, hover engine 15000 N along ship
  up, RCS 200 N per thruster, exhaust velocity 50000 m/s (main at full uses 0.6 kg/s, hover 0.3 kg/s).
- Small wings: vertical lift 2.0 m2, horizontal 1.5 m2; drag grows with angle of attack and near
  Mach 1. Elevator and ailerons only work in air. Cross sections x,y,z 10.5, 15, 5.8 m2.

## Launching into orbit (user manual)
### Launching into orbit
Launching from a planetary surface into a low orbit is one of the most basic problems in spaceflight. A suitable launch profile minimises fuel consumption, while keeping relevant parameters (acceleration, aerodynamic loads, heat generation, etc.) within predefined limits. The chosen profile will depend on the type of launch vehicle – the Space Shuttle has to follow a precisely defined launch trajectory with little deviation to reach orbit with limited propellant resources and without subjecting its crew to excessive forces at any phase of the ascent, while the futuristic Space Cruiser can achieve orbit effortlessly and nearly hands-off. Some general rules can however be formulated:
- The initial part of the ascent is vertical to leave the denser part of the atmosphere before the increasing airspeed leads to excessive drag and heating.
- Later the vessel pitches over to start building up the horizontal velocity component required for attaining orbit.
- The engines may be cut once the highest point of the projected trajectory (apoapsis) coincides with the target orbit altitude.
- Once that point is reached, the engines are engaged again in a prograde vessel orientation (aligned with the trajectory direction) for orbital insertion (lifting the lowest part of the orbit above the planet surface and sufficiently high above the atmosphere layer to enter a stable orbit).
- For efficiency reasons, launch direction should be prograde (in the direction of the planetary rotation, i.e. eastward on Earth) to get the surface velocity component for free. For the same reason, a launch site closer to the equator will be more efficient. (On Earth, a prograde equatorial launch saves Δv = 930 m/s compared to a retrograde launch).
- If a specific target orbit must be achieved (e.g. for rendezvous with an orbital station), this will determine a launch window (time) and launch azimuth (heading). The launch should take place when the launch site passes through the target orbital plane, and the azimuth is given by the inclination of the target plane at the launch latitude. This will minimise the requirement for later expensive orbital pane changes. The Map and Align orbital plane MFD modes help with picking launch window and azimuth.

## Changing the orbit (user manual)
### Changing the orbit
To change the shape of the orbit without changing the orbital plane, any thrust must be applied in the orbital plane (in-plane manoeuvres). An important consideration in orbit changes is the fact that the point in the orbit at which the engines are fired for the orbit change manoeuvre is also part of the new orbit (assuming a short, impulse-like burn). In other words, to modify a particular section of the orbit, the corresponding engine burn should occur on the opposite side of the orbit.
### Task: modifying apoapsis/periapsis distances
A common task is the raising or lowering of apoapsis (highest point of the orbit) or periapsis (lowest point of the orbit), for example for circularising an orbit after initial orbit insertion, or to initialise a change in orbital radius. In keeping with the above principle, the apoapsis distance is modified by an engine burn at periapsis, and vice versa:
- Increase apoapsis distance: Wait until the ship reaches periapsis. Apply thrust prograde (in the direction of the orbital velocity vector)
- Decrease apoapsis distance: Wait until the ship reaches periapsis. Apply thrust retrograde (opposite the direction of the orbital velocity vector)
- Increase periapsis distance: Wait until the ship reaches apoapsis. Apply thrust prograde.
- Decrease periapsis distance: Wait until the ship reaches apoapsis. Apply thrust retrograde.

## Example ascent from the quickstart (user manual)
Written for a different, larger winged craft (the manual's glider). Use the method, not its numbers.
### Space flight:
So far we have treated the glider much like a conventional aircraft. Now it is time to aim a bit higher …
- Take off (the ShuttlePB does it on the hover engine, see the briefing). Turn east (use the compass ribbon at the top edge of the HUD, or the one in the Surface MFD display) and pitch up to 50°.
- As you gain altitude, you will notice that your craft starts behaving differently, due to the reduction in atmospheric pressure. One of the effects is a loss of lift, which causes the flight path indicator (the ⊕ HUD marker) slowly to drift down. Another effect is the loss of response from your aerodynamic control surfaces.
- At about 40 km altitude your glider will start to drop its nose even while you are pulling back on the stick. That isn’t a problem for now – we have already left the denser parts of the atmosphere, and need to pick up horizontal speed to enter orbit anyway, so the levelling of the trajectory is a typical ascent profile for spacecraft – but before the flight path drops too low and you start to lose altitude, it is time to activate the RCS (Reaction Control System) by clicking on the right of the RCS Mode dial (on the right side of the instrument panel) or by pressing Num. You are now controlling your craft with attitude thrusters. The controls for pitch, yaw and roll remain the same, but the handling will feel different – without atmospheric friction, your craft will continue rotating until an opposite force is applied. If you lose control, the 5Num key is your friend. It will automatically engage RCS thrusters until any rotation is cancelled out (the killrot autopilot mode).
- Side note: You can fly most of your ascent trajectory with the Space Cruiser without activating RCS along the way. In fact, at this point you could probably just take your hands off the controls and leave the glider to its own devices, relying on the equilibrium between speed and atmospheric density to take you on a “natural” ascent profile. Try it later! You will need RCS later on to set up the final, orbit circularisation burn.
- Pitch down to about 20° to shift emphasis from gaining altitude to gaining tangential velocity. Your flight path indicator (which tells you the direction your vessel is actually going) should stay above 0°.
- Now is a good time to activate the Orbit mode in one of your MFDs. This shows the shape of your current orbit (the green ellipse) in relation to the planet surface (they grey circle), together with a list of orbital parameters along the left side of the display. You should switch the display to current orbital plane projection mode, by clicking the PRJ button until Prj SHP is shown in the top right corner of the display. Also select altitude readouts by clicking the DST button so that the PeR and ApR entries in the data column change to PeA and ApA (periapsis altitude and apoapsis altitude above ground), respectively.
- At the moment, your orbit will be a rather eccentric ellipse, which for the most part is below the Earth’s surface. This means that you are still on a suborbital trajectory rather than in a stable orbit. As you keep gaining tangential velocity, the orbit curve will start to expand. Once the green curve is completely above the planet surface (and sufficiently high above the atmosphere) you will have entered orbit.
- You probably won’t achieve this with a single continuous engine burn. Turn off the engines as soon as the highest point of your orbit (ApA, apoapsis altitude readout) is around 200 km (ApA 200k), even if the projected path is still suborbital. Apart from ApA the most important pieces of information from the Orbit display are periapsis altitude (PeA), eccentricity (Ecc) and orbital velocity (Vel). For this mission, the aim is to enter a stable circular orbit at about 200 km altitude. This requires both ApA and PeA to be at 200k, Ecc close to 0, and a velocity of approximately 7800 m/s.
- You are now nearly in orbit. All that remains to do is raise the periapsis (the lowest point of the orbit). This is done best when you reach apoapsis, which should be in half an orbit (or around 45 minutes) from your current position. Time to switch into an external camera mode and enjoy the view!
- It is also a good idea to switch the HUD from surface mode to orbit mode now. Do this by clicking the OBT button in the top left corner of the instrument panel, or by clicking the HUD button on the Orbit MFD. The keyboard shortcut for cycling through HUD modes is . In Orbit mode, the HUD flight path ladder is aligned with the orbital plane instead of the horizon plane, and there is a ribbon showing your orbital azimuth angle. It also shows indicators for prograde (the direction of your orbital velocity vector) and retrograde (the opposite direction).
- When you reach apoapsis, turn your craft prograde. You can see how close you are to apoapsis by checking the ApT (time to apoapsis) value in the Orbit MFD. If it takes too long, press  to engage time acceleration, and  to switch back. To turn prograde, you can operate the RCS manually until the prograde HUD marker (⊕) is centred in view, but it is easier to leave it to the automatic attitude control, by simply pressing the Prograde (PRO-G) button in the top right of the instrument panel. The keyboard shortcut is .
- Now fire your main engines again for final orbit insertion. The two parameters to watch are orbit eccentricity (Ecc) and periapsis altitude (PeA). The eccentricity value should get smaller, indicating that the orbit becomes more circular, while the periapsis altitude approaches the apoapsis altitude. Once the eccentricity value reaches a minimum, turn the main engines off. You can also deactivate the prograde altitude by clicking the PRO-G button again.

## License of the manual and source
MIT License

Copyright (c) 2022 SpaceXpanse Team
Copyright (c) 2000-2021 Martin Schweiger

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
