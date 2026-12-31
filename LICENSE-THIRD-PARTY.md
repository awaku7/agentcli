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
and includes Svelte runtime code. `src/uagent/static/tailwind-play.js` is a
vendored Tailwind CSS browser runtime. The font files in
`src/uagent/static/fonts/` and station dataset in `src/uagent/tools/data/` are
also redistributed. Their specific notices and licenses are recorded below.
The frontend lockfile contains build-time and platform-specific packages as
well; those are not all included in the built assets or Python distribution.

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

### Bundled Tailwind Play runtime

`src/uagent/static/tailwind-play.js` contains a browser runtime whose embedded
banner identifies Tailwind CSS 3.4.17. The file also retains notices for
`fill-range`, `is-number`, and `to-regex-range`, plus a version notice for
`cssesc` 3.0.0. The bundled code also includes Autoprefixer, PostCSS,
Browserslist, and didYouMean.js. Their notices and license terms are recorded
below; exact versions are not embedded in every retained notice.

#### Bundled MIT components

- Tailwind CSS 3.4.17 — Copyright Tailwind Labs, Inc.;
  https://github.com/tailwindlabs/tailwindcss
- `fill-range` — Copyright (c) 2014-present, Jon Schlinkert;
  https://github.com/jonschlinkert/fill-range
- `is-number` — Copyright (c) 2014-present, Jon Schlinkert;
  https://github.com/jonschlinkert/is-number
- `to-regex-range` — Copyright (c) 2015-present, Jon Schlinkert;
  https://github.com/micromatch/to-regex-range
- `cssesc` 3.0.0 — Copyright Mathias Bynens;
  https://github.com/mathiasbynens/cssesc
- Autoprefixer — Copyright 2013 Andrey Sitnik;
  https://github.com/postcss/autoprefixer
- PostCSS — Copyright 2013 Andrey Sitnik;
  https://github.com/postcss/postcss
- Browserslist — Copyright 2014 Andrey Sitnik and other contributors;
  https://github.com/browserslist/browserslist
- `braces` — MIT; https://github.com/micromatch/braces
- `debug` — MIT; https://github.com/debug-js/debug
- `micromatch` — MIT; https://github.com/micromatch/micromatch
- `ms` — MIT; https://github.com/vercel/ms
- `nanoid` — MIT; https://github.com/ai/nanoid
- `postcss-nested` — MIT; https://github.com/postcss/postcss-nested
- `resolve` — MIT; https://github.com/browserify/resolve

```text
MIT License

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

#### didYouMean.js

The bundle includes `didYouMean.js`, Copyright (c) 2013 Dave Porter, under
Apache License 2.0. The full Apache-2.0 license text is included in the
distribution's `LICENSE` file. Source: https://github.com/dcporter/didyoumean.js.

#### Can I Use browser-support data

Autoprefixer uses browser-support data from Can I Use. The associated
`caniuse-lite` data is licensed under Creative Commons Attribution 4.0
International (CC-BY-4.0). Preserve this attribution when redistributing that
data:

> Can I Use browser-support data from `caniuse-lite`, maintained by the
> Browserslist project; https://github.com/browserslist/caniuse-lite.

License: https://creativecommons.org/licenses/by/4.0/.

### Bundled fonts

The web frontend redistributes two Latin-subset WOFF2 font files in
`src/uagent/static/fonts/`:

- **Inter** (`inter-latin.woff2`): Copyright (c) 2016 The Inter Project
  Authors. https://github.com/rsms/inter
- **JetBrains Mono** (`jetbrains-mono-latin.woff2`): Copyright 2020 The
  JetBrains Mono Project Authors.
  https://github.com/JetBrains/JetBrainsMono

Both fonts are licensed under the SIL Open Font License, Version 1.1
(OFL-1.1). The font files may be bundled, embedded, and redistributed with
software, but may not be sold by themselves; font software and derivatives
must remain under OFL-1.1. Preserve each font's copyright notice and the
OFL-1.1 license when redistributing the font. The full license is available
at https://openfontlicense.org.

The complete SIL Open Font License, Version 1.1 text is reproduced here:

```text
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION AND CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) of the Font Software or with their
explicit written permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
OTHER DEALINGS IN THE FONT SOFTWARE.
```

### Bundled railway station data

`src/uagent/tools/data/jp_stations.json` contains station data derived from
the Ministry of Land, Infrastructure, Transport and Tourism (MLIT) National
Land Numerical Information Railway Data, FY2024 (N02). Provenance and the
upstream conversion source are recorded in
`src/uagent/tools/data/jp_stations.meta.json`.

The MLIT FY2024 railway-data page identifies the dataset's terms as
CC-BY-4.0. Attribute the source and identify UAG's processing when
redistributing or presenting the transformed station data; do not imply that
MLIT created the transformed data:

> Source: MLIT National Land Numerical Information Railway Data (FY2024),
> https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-N02-2024.html; station
> data derived through https://github.com/antfu/mlit-json/blob/main/data/stations.json
> and transformed for UAG.

License: Creative Commons Attribution 4.0 International (CC-BY-4.0),
https://creativecommons.org/licenses/by/4.0/. See also the
[MLIT terms and attribution guidance](https://nlftp.mlit.go.jp/ksj/other/agreement.html).

### Distribution scope

The Python wheel and source distribution include UAG's Apache-2.0-licensed
code, the bundled web assets and fonts listed above, and the railway station
data. Python dependencies declared by `pyproject.toml` are installed as
separate packages and are not copied into these distributions; optional
dependencies are not all installed by UAG. Their respective licenses apply
when those packages are installed or separately redistributed. The frontend
lockfile also includes build-time and platform-specific packages; their
presence in the lockfile alone does not mean they are shipped in the wheel.
Review exact resolved package versions and notices if producing an installer
or another distribution that bundles those dependencies.
