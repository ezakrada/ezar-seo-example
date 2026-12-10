# Article presentation

`coverImage` stays an optional HTTPS URL or `null`. A blank string is normalized
to no cover. The renderer never infers an article cover from a company logo,
favicon, generic Open Graph image or placeholder. Cover validation in the center
selects source evidence; the target additionally rejects recognisable branding
and placeholder filenames. Approved real media keeps its aspect ratio and uses
`object-fit: contain`, bounded to 420px high (280px on small screens).

The shared article structure uses `ezar-seo-editorial`, `ezar-seo-title`,
`ezar-seo-lead`, `ezar-seo-cover` and `ezar-seo-prose`. Body text stays within72ch;
headings, lists, code and wide tables remain readable on mobile. Styling is
scoped. Loading this stylesheet does not reset a customer's global header,
footer, logo, headings or image rules.

Generic PHP needs `php/editorial.php` beside `public-renderer.php`; the legacy
`render-example.php` delegates to this maintained renderer. Generic Node needs
`node/editorial.mjs` beside `public.mjs`. Include these runtime files in downloaded
packages as well as normal deployments.

## Native customer view preparation

The offline `editorial_prepare.py` reads fresh customer downloads and prepares
four reviewed views: Konteyner `blog.php`; Bilişim blog show/index and app layout.
Its manifest records exact source and output SHA256 values. It makes no network,
database or publication changes. Unrecognised or already patched contexts stop
preparation. Verify every current remote source hash before an atomic rollout.

Install the shared PHP helper as `seo-connector/editorial.php` for Konteyner,
and `seo-connector/common/editorial.php` for Bilişim. Install the corresponding
native rendering helper alongside it / in Laravel `app/Support` as documented.
Do not deploy the prepared views without these matching helper files.

The helper does not repair existing database cover values or content; handle
those through a separate reviewed operation preserving the publication journal.
Existing brand logos remain in native header/footer components.
