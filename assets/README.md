# assets/

Your artwork for the Live Simulation viewer. **Only your files belong here.**

All of it is made by people, nothing is AI-generated. The operators and visitors in
`characters/` and the state icons in `indicators/` were drawn by the project's author. The asset packs in `pixel-assets/` were
made by other artists and collected by the author, who designed the rooms (`floorplan/`)
from them.

The viewer draws placeholders in code, so nothing in this folder is generated.

```
assets/
  manifest.js                 which sprite shows which simulation state (frame sizes, fps, anchors)
  floorplan/                  background.png, foreground.png       (960 x 576)
                              layout.json: your Layout Studio prop layout; rebuild the
                              map from it with  python3 tools/compose_layout.py
  characters/operators/<look>/   idle.png, walk_down.png, ...      (32 x 40 frames)
  characters/visitors/<look>/    idle.png, walk_down.png, ...      (32 x 40 frames)
  rooms/<room>/               ready.png, occupied.png, ...         (size of the room)
  furniture/                  any props placed in viewer/config/layout.js
  indicators/                 hint_requested.png, ...              (24 x 24 frames)
  effects/                    task_start.png, ...                  (48 x 48 frames)
```

Full specs, naming, Procreate export settings and a checklist of every file:
[../ART_ASSET_GUIDE.md](../ART_ASSET_GUIDE.md).
