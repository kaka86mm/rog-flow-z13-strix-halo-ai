# Third-Party Notices & Attributions

This repository is licensed under the MIT License (see [LICENSE](LICENSE)) and builds upon, patches, or integrates with the following upstream open-source projects. Their respective copyright notices and licenses are preserved below.

---

## 1. `strix-halo-linux-setup` (MIT License)

Portions of `dashboard/` (tray launcher installer, configuration/notification helpers, and Command Center UI scaffolding) and `system/` (modprobe/hardware reset groundwork) are derived from **strix-halo-linux-setup**:

- Upstream repository: https://github.com/th3cavalry/strix-halo-linux-setup
- License: MIT License

```text
Copyright (c) strix-halo-linux-setup Contributors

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
```

---

## 2. `libosmos` (MIT License)

`patches/libosmos-0.37.0-gfx1151-muse-glimmer.patch` is a unified patchset against upstream **libosmos v0.37.0**:

- Upstream repository: https://github.com/mrsirg97-rgb/libosmos
- License: MIT License

```text
Copyright (c) libosmos Contributors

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
```

---

## 3. Lucide Icons (ISC License)

Vector SVG icon paths embedded in `dashboard/src/modules/ui_theme.py` and the dropdown chevron assets (`dashboard/assets/chevron-down-dark.svg`, `dashboard/assets/chevron-down-light.svg`) are adapted from **Lucide**:

- Upstream repository: https://github.com/lucide-icons/lucide
- License: ISC License

```text
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT).
All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any purpose with or without
fee is hereby granted, provided that the above copyright notice and this permission notice appear
in all copies.
```

---

## 4. External Runtime Dependencies (Not Bundled)

This repository includes launch scripts, systemd units, and integrations for the following separate upstream projects and models (install them separately under their own licenses):

| Project / Component | Upstream Source | License |
| :--- | :--- | :--- |
| **gufo** (`ghcr.io/gufo-org/toolboxes/gufo-runtime`) | https://github.com/gufo-org | See upstream repo |
| **FastFlowLM (`flm`)** | https://github.com/FastFlowLM/FastFlowLM | MIT (runtime) / upstream NPU & model terms |
| **z13ctl** | https://github.com/dahui/z13ctl | Apache-2.0 |
| **Model Weights** (`Qwen4-35B-A3B`, `Muse Glimmer 1.5 30B`, `d1-omni:2b`) | Respective model publishers (Hugging Face / FastFlowLM) | Subject to each model's own license |
