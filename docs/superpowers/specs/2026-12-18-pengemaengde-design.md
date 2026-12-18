# Pengemængde pr. land – kort design

**Formål:** Se for hvert land, om pengemængden vokser hurtigere eller langsommere (stramning/lempelse),
og kunne sammenligne landene i Sammenlign.

**Mål**
- Nyt kernepanel "Pengemængde" (% år/år) på hver landefane med en kilde, også med i Sammenlign.
- Ingen bestemt M (Eriks valg 2026-12-18): hvert land viser sin brede pengemængde, som landet selv
  definerer den (fx M2 i USA og Kina, M3 i Japan og Danmark, M4 i Storbritannien).
- Eurolandene viser euroområdets M3 via `R("ea_m3", ...)`, som de viser ECB's rente (ét fælles pengesystem).

**Ikke-mål:** niveauer i lokal valuta, flere pengemål (M1/M2/M3) pr. land, nye kilder med API-nøgle.

**Anti-mål:** et land med en serie, der er brudt eller stoppet. Så udelades panelet
(CLAUDE.md: et kernepanel udelades hellere, end at det viser noget forkert).

**Begrænsninger:** kun Pythons standardbibliotek; OECD-serier hentes samlet (hastighedsgrænse);
tests låser `CORE_TITLES` og rækkefølgen i `COMPARE_PARAMETERS`.

**Tilgange (undersøgt 2026-12-18)**
1. *OECD `DF_MONAGG` (bred pengemængde `MABM`, niveau i lokal valuta, ikke sæsonkorrigeret) + `"yoy"`* – valgt.
   Frisk til 2026-10 (Canada og Korea 2026-09) for USA, CAN, MEX, BRA, CHL, GBR, DNK, NOR, SWE, POL, CHE,
   TUR, CHN, JPN, KOR, IDN, IND. Vækstraterne passer med de officielle (USA M2, UK M4, Kina M2, Japan M3).
2. IMF `MFS_MA` (`BM_MAI`) for alle – fravalgt som hovedkilde: kun 16 af landene, mange stoppet i 2025
   (Danmark, Polen, Sverige, Thailand), Peru 2023, Canada 2008. Bruges kun til Malaysia (frisk til 2026-08).
3. FRED's OECD-kopier (`MABMM301..M189S`) – fravalgt: stoppede 2023-11.

**Uden panel:** Argentina (IMF til 2026-01), Peru (2023), Thailand (2025-05) og Vietnam (ingen data).

**Forsinkelse:** OECD-serierne får `max_age_days=150` (Canada/Korea er normalt 3–4 måneder gamle),
Malaysia `max_age_days=200` (IMF ca. 4 måneder).
