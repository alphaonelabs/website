# Alpha One Labs — Virtual Robotics Playground

A browser-based virtual robotics simulation environment for building, configuring, and testing autonomous mobile robots with real-time physics and sensor telemetry — no installation required.

---

## 🚀 Features

- **Modular Robot Builder** — Start from a blank chassis and attach sensors, wheels, and a manipulator arm.
- **Omni-Directional Movement** — Drive your robot with WASD or Arrow keys; adjust motor power and turning speed in real-time.
- **LiDAR Scanning** — A rotating 360° LiDAR sensor casts a detection beam. When it passes over an object, the **Detection Panel** reports the object's **shape** and **color**.
- **First-Person Camera** — Live FPV camera feed rendered from the robot's perspective directly in the browser.
- **Robotic Arm** — Pick up and drop coloured blocks using the SPACE key.
- **Telemetry HUD** — Real-time position, heading, and speed readout overlaid on the simulation canvas.

---

## 🛠️ Getting Started

The simulator pages can be opened directly. The landing page loads generated files, so rebuild those files after changing their source.

1. **Clone the repository:**
   ```bash
   git clone https://github.com/alphaonelabs/website.git
   cd website/botlab
   ```
2. `landing.jsx` is the landing-page source. `landing.js` is generated from it. `tailwind.css` is generated from `index.html`, `landing.jsx`, `tailwind.input.css`, and `tailwind.config.js`.
3. From `website/botlab`, rebuild the generated assets before previewing the landing page:
   ```bash
   npm ci
   npm run build
   npm run check
   ```
4. Open `index.html`, or serve this folder and visit the landing page, so the browser loads the newly generated `landing.js` and `tailwind.css`.
5. Click **Enter System** to launch the interactive playground (`home.html`).

Do not preview `index.html` after editing `index.html`, `landing.jsx`, `tailwind.input.css`, or `tailwind.config.js` until you have run `npm run build`. Commit the regenerated `landing.js` and `tailwind.css` with those changes. `npm run check` fails if those generated files are stale or missing. The page does not compile those sources in the browser.

---

## 🎮 Controls

| Key / Action | Function |
|---|---|
| `W` / `↑` | Move forward |
| `S` / `↓` | Move backward |
| `A` / `←` | Turn left |
| `D` / `→` | Turn right |
| `SPACE` | Pick up / Drop block (requires Arm) |

---

## 🧩 Robot Components

Add or remove components from the **Toolbox** panel on the left:

| Component | Description |
|---|---|
| **Chassis** | Core robot body — must be added before any other part |
| **Wheels (WASD)** | Enables keyboard-driven movement |
| **LiDAR** | Rotating laser scanner; detects nearby objects and reports shape & color |
| **Camera (View)** | First-person camera feed shown in the top-left overlay |
| **Arm (SPACE)** | Allows picking up and dropping blocks with the SPACE key |

---

## 📡 LiDAR Detection

When the LiDAR sensor is active, its beam sweeps 360° around the robot. When the beam intersects an object within range, the **Detection Panel** (bottom of the right sidebar) instantly displays:

- The **shape** of the detected object — `Square`, `Circle`, or `Triangle`
- The **color** of the detected object — e.g. `Red`, `Orange`, `Green`, `Blue`

---

## ⚙️ Settings (Right Sidebar)

| Setting | Description |
|---|---|
| **Power** | Motor power level (10 % – 100 %) |
| **Turn** | Turning speed (1° – 15°) |
| **Color** | Chassis colour picker |

The **Parts** section shows all currently attached components, and **Blocks** displays the number of interactive objects in the simulation.

---

## 🎨 Tech Stack

- **Pure HTML5/CSS3/JavaScript** — No frameworks required for the simulator
- **React 18** — Landing page animations (pinned CDN)
- **Tailwind CSS** — Prebuilt `tailwind.css` generated from the landing-page sources
- **GSAP 3.12** — Smooth scroll animations (CDN)
- **Canvas API** — Real-time 2D graphics rendering

---

## 🌐 Browser Support

| Browser | Version | Status |
|---------|---------|--------|
| Chrome | 90+ | ✅ Fully Supported |
| Firefox | 88+ | ✅ Fully Supported |
| Safari | 14+ | ✅ Fully Supported |
| Edge | 90+ | ✅ Fully Supported |

---

## 🗂️ Project Structure

```
botlab/
├── index.html              # Landing page
├── home.html               # Main robotics simulator
├── landing.jsx             # Landing-page source
├── landing.js              # Generated landing-page script
├── tailwind.css            # Generated landing-page styles
├── README.md               # This file
├── CONTRIBUTING.md         # Contribution guidelines
└── LICENSE                 # MIT License
```

---

## 🤝 Contributing

Contributions, bug reports, and feature requests are welcome!

1. Fork this repository
2. Create a new branch: `git checkout -b feature/your-feature-name`
3. Commit your changes: `git commit -m 'Add your feature'`
4. Push to your fork: `git push origin feature/your-feature-name`
5. Open a **Pull Request** against `main`

Please read [CONTRIBUTING.md](CONTRIBUTING.md) for detailed guidelines and open an [issue](https://github.com/alphaonelabs/website/issues) first to discuss major changes before starting work.

---

## 🗺️ Roadmap

- [ ] Save/Load robot configurations
- [ ] Obstacle course challenges with scoring
- [ ] Autonomous robot programming interface
- [ ] Multiplayer support (WebRTC)
- [ ] 3D rendering with Three.js
- [ ] Mobile touch controls
- [ ] Export simulation data (CSV/JSON)

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

---

*Built by [Alpha One Labs](https://github.com/alphaonelabs) — Advancing open science through education and robotics.*
