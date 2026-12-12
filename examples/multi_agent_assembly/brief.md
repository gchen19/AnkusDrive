# Product brief: NEMA 17 drive end for a small linear axis

Design the drive end of a small linear axis as an assembly of separately built parts.

- **Motor.** A NEMA 17 stepper, modelled as a stand-in part: 42.3 mm square body,
  40 mm long, a Ø22 mm × 2 mm pilot boss on the front face, a Ø5 mm shaft sticking
  out 24 mm from the front face, and four M3 tapped holes on the 31 mm square
  pattern in the front face.
- **Motor bracket.** An L-bracket the motor bolts to (front face against the
  bracket). Its motor face must conform to AnkusDrive's `nema17_face@1` interface
  type (Ø22 H7 pilot bore, four Ø3 holes on the 31 mm square).
- **Coupler.** A rigid Ø20 mm aluminium coupler joining the motor's Ø5 shaft to an
  Ø8 drive shaft, with a short gap between the two shaft ends inside it.
- **Drive shaft.** Ø8 mm steel, running at least 25 mm past the pillow block.
- **Pillow block.** Aluminium, with a plain Ø8 bore carrying the shaft.
- **Base plate.** 6061 aluminium, 8 mm thick. The bracket and the pillow block bolt
  down to it with M4 screws into tapped holes. Four Ø5.5 mm corner holes mount the
  plate itself.

Layout: the shaft axis is 40 mm above the base plate's top face and parallel to the
plate's long side. Motor front face to pillow block centre is about 90 mm.

Fits (gate them at merge): motor shaft in coupler H7/g6 at Ø5; drive shaft in
coupler H7/g6 at Ø8; drive shaft in pillow block H7/g6 at Ø8.

Nothing may collide, every part must be one clean solid, and every part must stay
inside the space the plan gives it.

**Deliverable:** one merged FreeCAD assembly that passes the interference, envelope,
interface-alignment and fit gates, with iso and front renders and a mass rollup.
