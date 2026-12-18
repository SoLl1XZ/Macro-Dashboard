# Pengemængde Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Kernepanelet "Pengemængde" (% år/år) på 24 landefaner og i Sammenlign.

**Architecture:** Ny OECD-dataflow `MONAGG` i `fetch_oecd` og en ny IMF-batchkilde `imf_money` (kun Malaysia).
Panelerne bygges af `add_money_supply_panels()` i `indicators.py`, sidst blandt hvert lands kernepaneler,
som `add_productivity_panels()`. Eurolande henviser til `ea_m3`.

**Tech Stack:** Python stdlib (unittest), vanilla JS (node --test).

**Spec:** `docs/superpowers/specs/2026-12-18-pengemaengde-design.md`

## Global Constraints

- Titel præcis "Pengemængde", enhed "% år/år", gruppe `CORE_GROUP`, sidst i `CORE_TITLES`.
- Sammenlign-slug `pengemaengde`.
- Ingen paneler for argentina, peru, thailand, vietnam.
- Kun Pythons standardbibliotek; ingen npm-pakker.

## Review Focus

- Tyrkiets ~30 % vækst: kun på egen fane og i Sammenlign (ingen regionsoversigt), så ingen anden graf flades ud.
- Hul i Tyrkiets serie (2023-08): `"yoy"` må ikke give en fejl, kun et manglende punkt (eksisterende transform).
- Forældet-grænsen: Korea/Canada (3–4 mdr.) må ikke vises som forældede → `max_age_days=150` låst i test.
- Eurolandenes panel er en reference, så Signaler tæller ikke euroområdets M3 seks gange (eksisterende mekanisme).
- Søgning på "m2"/"money" skal finde panelerne → synonymer i `lib.js`.

---

### Task 1: Hentning (OECD MONAGG + IMF MFS_MA)

**Files:** Modify `fetch_data.py`; Test `tests/test_fetch_data.py`

**Interfaces – Produces:** query `"MONAGG/MABM/<ISO3>"` for kilden `oecd`;
`fetch_imf_money(countries: list[str]) -> Batch` for kilden `imf_money`, query `"<ISO3>"`.

- [ ] Test `test_broad_money_is_the_unadjusted_level_in_local_currency`: URL indeholder
  `DSD_STES@DF_MONAGG,4.0/USA+GBR.M.MABM.XDC._Z.N._Z._Z.N?`.
- [ ] Test `FetchImfMoneyTest.test_broad_money_per_country`: URL indeholder `/IMF.STA,MFS_MA/MYS.BM_MAI.XDC.M?`,
  `"2026-M08"` → `"2026-08-01"`.
- [ ] Kør: FAIL. Implementér `OECD_DATAFLOWS["MONAGG"]`, `fetch_imf_money`, `BATCH_FETCHERS`, `SOURCE_NAMES`
  ("IMF") og kildelinket `https://data.imf.org/en/datasets/IMF.STA:MFS_MA`. Kør: PASS. Commit.

### Task 2: Paneler, Sammenlign og søgning

**Files:** Modify `indicators.py`, `lib.js`, `CLAUDE.md`; Test `tests/test_indicators.py`, `tests/js/*.test.js`

**Interfaces – Consumes:** Task 1's queries. **Produces:** paneler `"<section>_money"`, serie-keys `"<section>_money"`.

- [ ] Test `MoneySupplyTest`: 24 paneler med titlen "Pengemængde"; de 6 eurolande har præcis `Ref("ea_m3", "Euroområdet")`;
  17 har `oecd`, `MONAGG/MABM/<kode>`, `"yoy"`, `max_age_days=150`; malaysia har `imf_money`, `"MYS"`, `"yoy"`, 200;
  ingen for argentina/peru/thailand/vietnam.
- [ ] JS-test: søgning efter "m2" finder et dokument med titlen "Pengemængde".
- [ ] Kør: FAIL. Implementér `CORE_TITLES += "Pengemængde"`, `MONEY_SUPPLY_CODES`, `EURO_MONEY_SECTIONS`,
  `add_money_supply_panels()`; `COMPARE_PARAMETERS += { slug: "pengemaengde", title: "Pengemængde" }`;
  synonymer `m1/m2/m3/m4/money` → `pengemaengde`. Opdatér CLAUDE.md (kilder, faldgruber). Kør alle tests: PASS. Commit.

### Task 3: Verifikation med rigtige data

- [ ] Kør de nye serier mod OECD/IMF (uden at committe `data/data.js`), tjek seneste værdier og at intet er forældet.
- [ ] Browser-stresstest ved 320/768/1280 px (`tests/run_browser_stress.mjs`) med `CHROME=/opt/pw-browsers/chromium`.
