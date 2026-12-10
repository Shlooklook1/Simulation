# assets/

Your artwork for the Live Simulation viewer. **Only your files belong here.**
The viewer draws placeholders in code, so nothing in this folder is generated.

```
assets/
  manifest.js                 which sprite shows which simulation state (frame sizes, fps, anchors)
  floorplan/                  background.png, foreground.png       (960 x 576)
  characters/operators/<look>/   idle.png, walk_down.png, ...      (32 x 40 frames)
  characters/visitors/<look>/    idle.png, walk_down.png, ...      (32 x 40 frames)
  rooms/<room>/               ready.png, occupied.png, ...         (size of the room)
  furniture/                  any props placed in viewer/config/layout.js
  indicators/                 hint_requested.png, ...              (24 x 24 frames)
  effects/                    task_start.png, ...                  (48 x 48 frames)
```

Full specs, naming, Procreate export settings and a checklist of every file:
[../ART_ASSET_GUIDE.md](../ART_ASSET_GUIDE.md).
