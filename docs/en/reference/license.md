# License and Compliance

MinerU is licensed under [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0), subject to the additional terms in [`LICENSE.md`](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md). Except where those additional terms expressly modify or supplement it, Apache License 2.0 governs your rights and obligations.

## 1. Commercial use and thresholds

MinerU may be used commercially without a separate commercial license. A separate commercial license from the MinerU Team is required only if you and your Affiliates, on a consolidated basis, meet either condition below before continuing such use:

| Condition | Threshold |
| --- | --- |
| Monthly active users (MAU) | Exceed 100 million |
| Total monthly revenue | Exceed USD 20 million |

“Affiliates” means any legal entity that directly or indirectly controls, is controlled by, or is under common control with you. “Control” means the power to direct the management and operating decisions of an entity, whether through equity ownership, voting rights, contractual arrangements, or otherwise.

## 2. Online service attribution obligation

If you provide online services to third parties based on MinerU, you must clearly and prominently indicate that MinerU is used in either:

- the interface of the relevant product or service; or
- a prominent place in your publicly available documentation.

The entry points shipped with MinerU already carry this attribution and can be used as a compliance reference:

| Entry point | Where the attribution appears |
| --- | --- |
| WebUI (`mineru-webui`) | Page footer: “Document extraction powered by MinerU · License” |
| V1 HTTP API (`mineru-api`) | Intro text of `/docs` and `/openapi.json`, plus the `info.license` field |
| Router / File Parse / Doclib services | Intro text and `info.license` field of each OpenAPI document |
| Monitor page (`/monitor`) | Page footer with the MinerU attribution and license link |

`mineru/licensing.py` is the single source of the attribution wording and links. If you fork or re-skin the product, keep an equivalent interface or documentation notice; removing the attribution terminates the license automatically.

## 3. Termination

This License and all rights granted under it terminate automatically, without further notice from the Licensor, if:

- a separate commercial license is required under Section 1 but is not obtained before continuing such use; or
- the attribution obligation under Section 2 is not complied with.

## 4. Notes on redistribution

When distributing or redistributing MinerU (including modified versions) under Section 4 of Apache License 2.0, you must:

1. include `LICENSE.md` and `NOTICE` (both ship inside the Python distribution);
2. keep the existing copyright and license notices in source files;
3. state changes made to the files you modified;
4. keep third-party notices. See `NOTICE` and the license files shipped next to each component (for example `mineru/resources/pdf_preview/vendor/pdfjs/LICENSE*`).

## 5. Fork and upstream rights

This repository is a source fork of [opendatalab/MinerU](https://github.com/opendatalab/MinerU). The MinerU name, logo, models, papers and upstream source code belong to OpenDataLab:

- upstream code stays under this License, and the fork increment is distributed together with it under the same terms: the fork **claims no rights over upstream code, relicenses none of it, and does not modify the additional terms published by the MinerU Team**;
- interpretation of the license text, the Middle JSON protocol and the public API remains with upstream; this fork is not affiliated with, endorsed by, or supported by OpenDataLab;
- artifacts carry a `+narrative` local version label (ADR-0040) so a fork build is never mistaken for an upstream release;
- fork-only modules (`mineru/queue`, `mineru/translate`, `mineru/monitor`, `mineru/licensing.py`, `mineru/parser/jobs_*`, `desktop/`, and others) are maintained here; their defects should not be reported upstream;
- deliberate divergences from upstream are itemized in `docs/next/upstream-behavior-review.md`, and most of them are product positions rather than defects;
- when redistributing, keep the upstream credit required by `LICENSE.md` and `NOTICE`, and do not describe fork behaviour as upstream behaviour.

## 6. Frequently asked questions

**Do CLI, SDK, or offline batch use require attribution?** Section 2 applies to online services offered to third parties. Self-hosted or offline processing does not trigger the attribution obligation, but redistribution still follows Section 4.

**Do internal deployments for our own employees require attribution?** Deployments restricted to internal users are not online services offered to third parties. If the same deployment is opened to external users, the attribution applies.

**Must the attribution use exact wording?** The additional terms only require the notice to be clear and prominent. Even when you ship unrelated branding, you must still tell users, in a way they can see, that MinerU is used and link to the license.

The authoritative text is [`LICENSE.md`](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md); this page is operational guidance and does not modify any term.
