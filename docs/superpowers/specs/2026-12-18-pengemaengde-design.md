# Pengemængde pr. land – kort design

**Formål:** Se for hvert land, om pengemængden vokser hurtigere eller langsommere (stramning/lempelse),
og kunne sammenligne landene i Sammenlign.

**Mål**
- Nyt kernepanel "Pengemængde" (% år/år) på hver landefane, også med i Sammenlign.
- Samme mål for alle lande: den brede pengemængde, defineret ens (Eriks valg 2026-12-18, frem for
  bogstavelig M2, som betyder noget forskelligt fra land til land).
- Eurolandene viser euroområdets tal via `R(...)`, som de viser ECB's rente (ét fælles pengesystem).

**Ikke-mål:** niveauer i lokal valuta, flere pengemål (M1/M2/M3) pr. land, nye kilder med API-nøgle.

**Anti-mål:** et land med en serie, der er brudt, forkert defineret eller stoppet. Så udelades panelet
(CLAUDE.md: et kernepanel udelades hellere, end at det viser noget forkert).

**Begrænsninger:** kun Pythons standardbibliotek; serier hentes samlet pr. kilde (OECD/IMF-hastighedsgrænser);
højst 12 linjer pr. graf; tests låser `CORE_TITLES` og menurækkefølgen.

**Tilgange**
1. *IMF's pengestatistik (bred pengemængde) for alle ikke-eurolande + euroområdet fra ECB* – valgt.
   Ens definition, én samlet forespørgsel, men 2–3 måneder forsinket.
2. Hvert lands egen M2 fra nationale kilder – fravalgt: forskellige definitioner, mange kilder.
3. OECD/FRED's gamle M3-kopier (`MABMM301`) – fravalgt, hvis de er stoppet (tjekkes).

**Overladt til bygningen:** de præcise IMF-serienøgler, hvilke lande der har brugbare data
(krydstjek mod nationale tal, hvor muligt), `max_age_days` for de forsinkede serier, og hvilken
euroområde-serie (M3 findes allerede som `ea_m3`) eurolandene henviser til.
