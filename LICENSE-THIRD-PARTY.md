# Third-Party Licenses

## DB-IP Lite

The GeoIP tool can read a user-supplied local database in MMDB format. The
current source tree does not include a DB-IP Lite database file. If a user or
distributor supplies DB-IP Lite data, that dataset is licensed under the
Creative Commons Attribution 4.0 International License (CC-BY 4.0).

- Source: https://db-ip.com/db/lite.php
- License: https://creativecommons.org/licenses/by/4.0/

When using the local GeoIP database feature (`UAGENT_GEOIP_DB_PATH`),
please ensure that the DB-IP attribution is visible in your application
or documentation, as required by the CC-BY 4.0 license. The GeoIP tool's
`source` result can display the configured attribution when
`UAGENT_GEOIP_DB_ATTRIBUTION` is set; for DB-IP Lite, use `DB-IP Lite by DB-IP.com (CC BY 4.0)`.

## Third-party software and redistribution

UAG is licensed under Apache-2.0. That license does not replace the licenses
of third-party software or data. Python dependency definitions are in
`pyproject.toml`; frontend and VS Code dependency lockfiles are in
`frontend/package-lock.json` and `vscode-extension/package-lock.json`.

Optional Python packages may be installed separately or on demand. If a
release bundles or redistributes one, include that exact version's license
texts and notices and meet its source-code or relinking requirements where
applicable. The manifests do not pin every Python optional dependency, so
review the resolved package versions used by each release rather than treating
this file as a complete version-specific inventory.

### Components requiring particular license review

- **PySide6 / Qt for Python** is used by GUI and some optional Bluetooth
  functionality. Qt for Python contains components offered under LGPLv3,
  GPLv3, or commercial terms; check the precise Qt modules and distribution
  method. If redistributing Qt binaries, include the applicable license and
  notices and comply with that license's requirements. See the
  [Qt for Python licensing guide](https://doc.qt.io/qtforpython-6/licenses.html)
  and [commercial-use guidance](https://doc.qt.io/qtforpython-6/commercial/index.html).
- **CairoSVG** is an optional SVG renderer under LGPL-3.0-or-later. If it is
  redistributed with UAG, retain its license and comply with the LGPL terms.
  See [CairoSVG](https://github.com/Kozea/CairoSVG).
- **python-dali** is an optional DALI integration. Its PyPI metadata identifies
  an LGPL license, while the upstream repository does not provide a machine-
  readable SPDX identifier. Verify the license file for the exact package
  version before redistributing it. See [python-dali](https://github.com/sde1000/python-dali).
- **PyMuPDF** has been removed from UAG's PDF-extraction fallback and automatic
  install allowlist because it is offered under AGPL or a commercial license.
  PDF extraction uses **pypdf** instead (BSD-3-Clause). See the
  [PyMuPDF licensing information](https://pymupdf.readthedocs.io/en/latest/about.html)
  and [pypdf on PyPI](https://pypi.org/project/pypdf/).

### Bundled web frontend

The web frontend's built JavaScript is shipped in `src/uagent/static/assets/`
and includes Svelte runtime code. The locked frontend production dependency
metadata currently declares MIT and Apache-2.0 licenses; preserve the
copyright and license notices from the exact packages included in each built
asset. The frontend lockfile is the versioned dependency inventory. Build or
release artifacts should carry the applicable notices alongside the UAG
Apache-2.0 license.

### Svelte MIT license notice

The bundled Svelte runtime is MIT-licensed. Preserve this notice in
redistributions that include the generated frontend assets:

```text
Copyright (c) 2016-2025 [Svelte Contributors](https://github.com/sveltejs/svelte/graphs/contributors)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
