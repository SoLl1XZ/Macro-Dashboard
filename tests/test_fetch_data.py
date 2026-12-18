import contextlib
import http.client
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import fetch_data
from fetch_data import (apply_transforms, build_payload, extend_with_previous, fetch_source, load_previous_payload,
                        normalize_period, parse_number, reuse_previous_data, source_url,
                        write_data_js)
from indicators import Panel, Ref, Series


class NormalizePeriodTest(unittest.TestCase):
    def test_all_api_formats_become_iso_dates(self):
        cases = {
            "2026-10-05": "2026-10-05",  # FRED, ECB, BIS daily
            "2026M10D06": "2026-10-06",  # Statbank daily
            "2026-08": "2026-08-01",     # ECB, Eurostat, OECD monthly
            "2026M08": "2026-08-01",     # Statbank monthly
            "2026-M08": "2026-08-01",    # IMF monthly
            "2026-Q2": "2026-04-01",     # ECB quarterly
            "2026K4": "2026-10-01",      # Statbank quarterly (Danish "kvartal")
            "2026": "2026-01-01",        # IMF annual
        }
        for period, expected in cases.items():
            with self.subTest(period=period):
                self.assertEqual(normalize_period(period), expected)

    def test_unknown_format_raises(self):
        with self.assertRaises(ValueError):
            normalize_period("week 5")


class ParseNumberTest(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(parse_number("3.5"), 3.5)
        self.assertEqual(parse_number(2), 2.0)

    def test_missing_value_markers_become_none(self):
        for marker in ("", ".", "..", "NaN", None):
            with self.subTest(marker=marker):
                self.assertIsNone(parse_number(marker))


class FetchSourceTest(unittest.TestCase):
    def test_one_failing_query_does_not_stop_the_others(self):
        def fake_fetch(query: str):
            if query == "BAD":
                raise TimeoutError("timed out")
            return [("2026-01-01", 1.0)]

        with mock.patch.dict(fetch_data.SINGLE_FETCHERS, {"fred": fake_fetch}):
            batch, errors = fetch_source("fred", ["GOOD", "BAD"])
        self.assertEqual(batch["GOOD"], [("2026-01-01", 1.0)])
        self.assertIn("TimeoutError", errors["BAD"])
        self.assertNotIn("GOOD", errors)

    def test_empty_result_counts_as_error(self):
        with mock.patch.dict(fetch_data.SINGLE_FETCHERS, {"fred": lambda query: []}):
            _, errors = fetch_source("fred", ["EMPTY"])
        self.assertEqual(errors["EMPTY"], "No observations returned")

    def test_failing_batch_marks_every_query_as_failed(self):
        def broken_batch(queries):
            raise ConnectionError("API down")

        with mock.patch.dict(fetch_data.BATCH_FETCHERS, {"oecd": broken_batch}):
            batch, errors = fetch_source("oecd", ["FINMARK/IRLT/DEU", "FINMARK/IRLT/FRA"])
        self.assertEqual(batch, {})
        self.assertEqual(set(errors), {"FINMARK/IRLT/DEU", "FINMARK/IRLT/FRA"})

    def test_partly_failing_batch_keeps_what_worked(self):
        def half_broken_batch(queries):
            raise fetch_data.PartialBatch({"GOOD": [("2026-01-01", 1.0)]}, {"BAD": "HTTPError: 403"})

        with mock.patch.dict(fetch_data.BATCH_FETCHERS, {"oecd": half_broken_batch}):
            batch, errors = fetch_source("oecd", ["GOOD", "BAD"])
        self.assertEqual(batch["GOOD"], [("2026-01-01", 1.0)])
        self.assertEqual(errors, {"BAD": "HTTPError: 403"})


class ApplyTransformsTest(unittest.TestCase):
    def test_year_over_year_is_applied(self):
        cpi = Series("cpi", "CPI", "fred", "CPI", "yoy")
        index_values = [("2025-01-01", 100.0), ("2026-01-01", 103.0)]
        processed, errors = apply_transforms([cpi], {"cpi": index_values}, {})
        self.assertAlmostEqual(processed["cpi"][0][1], 3.0)
        self.assertEqual(errors, {})

    def test_ratio_and_real_price_are_computed_from_their_inputs(self):
        oil = Series("oil", "Olie", "fred", "OIL")
        cpi = Series("cpi", "CPI-niveau", "fred", "CPI")
        oil_cpi = Series("oil_cpi", "Olie/CPI", "derived", ("oil", "cpi"), "ratio")
        real_oil = Series("real_oil", "Real olie", "derived", ("oil", "cpi"), "real")
        observations = {"oil": [("2000-01-01", 25.0), ("2026-01-01", 80.0)],
                        "cpi": [("2000-01-01", 170.0), ("2026-01-01", 340.0)]}
        processed, _ = apply_transforms([oil, cpi, oil_cpi, real_oil], observations, {})
        self.assertAlmostEqual(processed["oil_cpi"][1][1], 80.0 / 340.0)
        self.assertEqual(processed["real_oil"], [("2000-01-01", 50.0), ("2026-01-01", 80.0)])

    def test_drawdown_is_computed_from_its_single_input(self):
        index = Series("idx", "Indeks", "oecd", "FINMARK/SHARE/USA")
        fall = Series("idx_dd", "Fald fra toppen", "derived", ("idx",), "drawdown")
        observations = {"idx": [("2026-01-01", 200.0), ("2026-02-01", 150.0)]}
        processed, errors = apply_transforms([index, fall], observations, {})
        self.assertEqual(processed["idx_dd"], [("2026-01-01", 0.0), ("2026-02-01", -25.0)])
        self.assertEqual(errors, {})

    def test_spread_with_failed_input_becomes_an_error(self):
        it = Series("it", "Italien", "oecd", "FINMARK/IRLT/ITA")
        de = Series("de", "Tyskland", "oecd", "FINMARK/IRLT/DEU")
        it_de = Series("it_de", "IT − DE", "derived", ("it", "de"), "spread")
        processed, errors = apply_transforms(
            [it, de, it_de], {"it": [("2026-01-01", 4.0)]}, {"de": "TimeoutError: x"})
        self.assertIn("it", processed)
        self.assertEqual(errors["it_de"], "Missing input: de")
        self.assertEqual(errors["de"], "TimeoutError: x")


class BuildPayloadTest(unittest.TestCase):
    def make_panel(self, *series: Series) -> Panel:
        return Panel("p", "us", "Test", "%", "Beskrivelse", series)

    def test_failed_series_has_error_and_no_data(self):
        panel = self.make_panel(Series("ok", "OK", "fred", "A"), Series("bad", "Bad", "fred", "B"))
        payload = build_payload([panel], {"ok": [("2026-01-01", 1.0)]},
                                {"bad": "TimeoutError: x"}, today="2026-10-07")
        ok, bad = payload["panels"][0]["series"]
        self.assertIsNone(ok["error"])
        self.assertEqual(ok["data"], [["2026-01-01", 1.0]])
        self.assertEqual(ok["summary"]["last"], 1.0)
        self.assertEqual(bad["error"], "TimeoutError: x")
        self.assertEqual(bad["data"], [])
        self.assertIsNone(bad["summary"])

    def test_imf_series_marks_current_year_as_forecast(self):
        panel = self.make_panel(Series("gdp", "BNP", "imf_weo", "NGDP_RPCH/WEOWORLD"))
        payload = build_payload([panel], {"gdp": [("2026-01-01", 3.1)]}, {}, today="2026-10-07")
        self.assertEqual(payload["panels"][0]["series"][0]["forecastFrom"], "2026-01-01")

    def test_reference_lines_are_passed_to_the_page(self):
        panel = Panel("p", "us", "Test", "%", "Beskrivelse", (Series("x", "X", "fred", "X"),),
                      reference_lines=((2.0, "Mål 2 %"),))
        payload = build_payload([panel], {"x": [("2026-01-01", 2.5)]}, {}, today="2026-10-07")
        self.assertEqual(payload["panels"][0]["referenceLines"], [{"value": 2.0, "label": "Mål 2 %"}])

    def test_a_series_own_delay_decides_if_it_is_stale(self):
        quarterly = [("2025-01-01", 1.0), ("2025-04-01", 1.0), ("2025-07-01", 1.0), ("2025-10-01", 1.0),
                     ("2026-01-01", 1.0)]
        usual = Series("usual", "Usual", "bis", "Q")
        slow = Series("slow", "Slow", "bis", "Q", max_age_days=365)
        payload = build_payload([self.make_panel(usual, slow)], {"usual": quarterly, "slow": quarterly}, {},
                                today="2026-10-07")
        stale = [series["stale"] for series in payload["panels"][0]["series"]]
        self.assertEqual(stale, [True, False])

    def test_reference_is_passed_as_a_pointer_to_its_owner(self):
        panel = self.make_panel(Series("x", "X", "fred", "X"), Ref("other", "Andet land"))
        payload = build_payload([panel], {"x": [("2026-01-01", 1.0)]}, {}, today="2026-10-07")
        self.assertEqual(payload["panels"][0]["series"][1], {"ref": "other", "label": "Andet land"})

    def test_sections_carry_their_region(self):
        payload = build_payload([], {}, {}, today="2026-10-07")
        self.assertTrue(all("region" in section for section in payload["sections"]))

    def test_observations_before_display_start_are_dropped(self):
        panel = self.make_panel(Series("x", "X", "fred", "X"))
        observations = {"x": [("1999-06-01", 1.0), ("2000-01-01", 2.0)]}
        payload = build_payload([panel], observations, {}, today="2026-10-07")
        self.assertEqual(payload["panels"][0]["series"][0]["data"], [["2000-01-01", 2.0]])


class HttpRetryTest(unittest.TestCase):
    """http_get's retries, with urlopen replaced so nothing goes over the network."""

    CSV = b"observation_date,X\n2026-07-01,3158.3\n"

    @staticmethod
    def not_found():
        # With a body (fp), so unittest can print the error if a test fails.
        return urllib.error.HTTPError("https://example.org", 404, "Not Found", {}, io.BytesIO(b""))

    def ok(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = self.CSV
        return response

    def test_fred_tries_a_404_once_more(self):
        # FRED answered 404 for two existing series from GitHub's servers (2026-10-08).
        with mock.patch.object(fetch_data.urllib.request, "urlopen", side_effect=[self.not_found(), self.ok()]), \
                mock.patch.object(fetch_data.time, "sleep"):
            self.assertEqual(fetch_data.fetch_fred("PALUMUSDM"), [("2026-07-01", 3158.3)])

    def test_a_lasting_404_fails_after_the_second_try(self):
        with mock.patch.object(fetch_data.urllib.request, "urlopen",
                               side_effect=[self.not_found(), self.not_found(), self.ok()]) as urlopen, \
                mock.patch.object(fetch_data.time, "sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                fetch_data.fetch_fred("NOSUCHSERIES")
        self.assertEqual(urlopen.call_count, 2)

    def test_a_dropped_connection_is_tried_again(self):
        # Statistics Denmark closed the connection without an answer once (2026-10-08).
        dropped = http.client.RemoteDisconnected("Remote end closed connection without response")
        with mock.patch.object(fetch_data.urllib.request, "urlopen", side_effect=[dropped, self.ok()]), \
                mock.patch.object(fetch_data.time, "sleep"):
            self.assertEqual(fetch_data.http_get("https://example.org/data"), self.CSV.decode())

    def test_a_cut_off_answer_is_tried_again(self):
        cut_off = mock.MagicMock()
        cut_off.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b"observation_da")
        with mock.patch.object(fetch_data.urllib.request, "urlopen", side_effect=[cut_off, self.ok()]), \
                mock.patch.object(fetch_data.time, "sleep"):
            self.assertEqual(fetch_data.http_get("https://example.org/data"), self.CSV.decode())

    def test_other_sources_give_up_on_a_404_at_once(self):
        # For them a 404 means a wrong query, which no retry can fix.
        with mock.patch.object(fetch_data.urllib.request, "urlopen", side_effect=[self.not_found(), self.ok()]) as urlopen, \
                mock.patch.object(fetch_data.time, "sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                fetch_data.http_get("https://example.org/data")
        self.assertEqual(urlopen.call_count, 1)


class FetchEurostatTest(unittest.TestCase):
    """fetch_eurostat with a canned JSON-stat answer instead of the network."""

    def answer(self, sizes: dict, values: dict) -> str:
        times = {"2026-07": 0, "2026-08": 1}
        return json.dumps({
            "id": list(sizes), "size": list(sizes.values()), "value": values,
            "dimension": {"time": {"category": {"index": times}}},
        })

    def test_values_are_matched_to_their_periods(self):
        text = self.answer({"geo": 1, "time": 2}, {"0": 1.5, "1": 2.5})
        with mock.patch.object(fetch_data, "http_get", return_value=text):
            self.assertEqual(fetch_data.fetch_eurostat("ds?geo=DE"),
                             [("2026-07-01", 1.5), ("2026-08-01", 2.5)])

    def test_unknown_code_says_so(self):
        text = self.answer({"geo": 0, "time": 2}, {})
        with mock.patch.object(fetch_data, "http_get", return_value=text):
            with self.assertRaisesRegex(ValueError, "may not exist"):
                fetch_data.fetch_eurostat("ds?geo=EA")

    def test_unfixed_dimension_is_ambiguous(self):
        text = self.answer({"unit": 2, "time": 2}, {})
        with mock.patch.object(fetch_data, "http_get", return_value=text):
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                fetch_data.fetch_eurostat("ds?geo=DE")


class FetchBisTest(unittest.TestCase):
    """fetch_bis with canned SDMX-CSV answers instead of the network."""

    POLICY_RATE = "DATAFLOW,FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\nBIS:WS_CBPOL(1.0),D,US,2026-09-28,3.875\n"
    TOTAL_CREDIT = ("DATAFLOW,FREQ,BORROWERS_CTY,TIME_PERIOD,OBS_VALUE\n"
                    "BIS:WS_TC(2.0),Q,KR,2025-Q4,86.0\nBIS:WS_TC(2.0),Q,KR,2026-Q1,85.1\n")

    def test_plain_key_means_policy_rates(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.POLICY_RATE) as http_get:
            self.assertEqual(fetch_data.fetch_bis("D.US"), [("2026-09-28", 3.875)])
        self.assertIn("/WS_CBPOL/1.0/D.US?", http_get.call_args.args[0])

    def test_named_dataflow_uses_its_own_version(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.TOTAL_CREDIT) as http_get:
            observations = fetch_data.fetch_bis("WS_TC/Q.KR.H.A.M.770.A")
        self.assertEqual(observations, [("2025-10-01", 86.0), ("2026-01-01", 85.1)])
        self.assertIn("/WS_TC/2.0/Q.KR.H.A.M.770.A?", http_get.call_args.args[0])


class FetchOecdTest(unittest.TestCase):
    """fetch_oecd with canned SDMX-CSV answers instead of the network."""

    YIELDS = ("DATAFLOW,REF_AREA,FREQ,MEASURE,TIME_PERIOD,OBS_VALUE\n"
              "x,DEU,M,IRLT,2026-08,3.18\nx,FRA,M,IRLT,2026-08,4.0\n")
    CONFIDENCE = "DATAFLOW,REF_AREA,FREQ,MEASURE,TIME_PERIOD,OBS_VALUE\nx,DEU,M,CCICP,2026-09,98.7\n"

    def test_one_request_per_dataflow_and_measure(self):
        queries = ["FINMARK/IRLT/DEU", "FINMARK/IRLT/FRA", "CLI/CCICP/DEU"]
        with mock.patch.object(fetch_data, "http_get", side_effect=[self.YIELDS, self.CONFIDENCE]) as http_get:
            batch = fetch_data.fetch_oecd(queries)
        urls = [call.args[0] for call in http_get.call_args_list]
        self.assertIn("DSD_STES@DF_FINMARK,4.0/DEU+FRA.M.IRLT.PA.....?", urls[0])
        self.assertIn("DSD_STES@DF_CLI,4.1/DEU.M.CCICP.IX._Z.AA.IX._Z.H?", urls[1])
        self.assertEqual(batch["FINMARK/IRLT/FRA"], [("2026-08-01", 4.0)])
        self.assertEqual(batch["CLI/CCICP/DEU"], [("2026-09-01", 98.7)])

    def test_share_prices_are_fetched_as_an_index(self):
        # The unit is part of the key: FINMARK's rates are in percent (PA), share prices an index.
        answer = "DATAFLOW,REF_AREA,FREQ,MEASURE,TIME_PERIOD,OBS_VALUE\nx,USA,M,SHARE,2026-09,226.1\n"
        with mock.patch.object(fetch_data, "http_get", return_value=answer) as http_get:
            batch = fetch_data.fetch_oecd(["FINMARK/SHARE/USA"])
        self.assertIn("DSD_STES@DF_FINMARK,4.0/USA.M.SHARE.IX.....?", http_get.call_args.args[0])
        self.assertEqual(batch["FINMARK/SHARE/USA"], [("2026-09-01", 226.1)])

    def test_productivity_is_annual_in_constant_ppp_dollars(self):
        answer = "DATAFLOW,REF_AREA,TIME_PERIOD,OBS_VALUE\nx,DNK,2025,96.2\nx,DNK,2024,93.5\n"
        with mock.patch.object(fetch_data, "http_get", return_value=answer) as http_get:
            batch = fetch_data.fetch_oecd(["PDB/GDPHRS/DNK"])
        self.assertIn("DSD_PDB@DF_PDB,/DNK.A.GDPHRS._T.USD_PPP_H.LR.N._Z.PPP?", http_get.call_args.args[0])
        self.assertEqual([value for _, value in batch["PDB/GDPHRS/DNK"]], [93.5, 96.2])

    def test_broad_money_is_the_unadjusted_level_in_local_currency(self):
        # Level in domestic currency, not seasonally adjusted: the "yoy" transform makes it growth.
        answer = "DATAFLOW,REF_AREA,TIME_PERIOD,OBS_VALUE\nx,USA,2026-10,23459700\nx,GBR,2026-10,3840957\n"
        with mock.patch.object(fetch_data, "http_get", return_value=answer) as http_get:
            batch = fetch_data.fetch_oecd(["MONAGG/MABM/USA", "MONAGG/MABM/GBR"])
        self.assertIn("DSD_STES@DF_MONAGG,4.0/USA+GBR.M.MABM.XDC._Z.N._Z._Z.N?", http_get.call_args.args[0])
        self.assertEqual(batch["MONAGG/MABM/GBR"], [("2026-10-01", 3840957.0)])

    def test_country_missing_from_the_answer_gets_no_observations(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.CONFIDENCE):
            batch = fetch_data.fetch_oecd(["CLI/CCICP/DEU", "CLI/CCICP/NOR"])
        self.assertEqual(batch["CLI/CCICP/NOR"], [])  # fetch_source reports it as an error

    def test_a_failed_request_only_fails_its_own_queries(self):
        def answer(url, *args, **kwargs):
            if "DF_CLI" in url:
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            return self.YIELDS

        with mock.patch.object(fetch_data, "http_get", side_effect=answer):
            with self.assertRaises(fetch_data.PartialBatch) as raised:
                fetch_data.fetch_oecd(["FINMARK/IRLT/DEU", "CLI/CCICP/DEU"])
        self.assertEqual(raised.exception.batch["FINMARK/IRLT/DEU"], [("2026-08-01", 3.18)])
        self.assertIn("403", raised.exception.errors["CLI/CCICP/DEU"])


class FetchImfQneaTest(unittest.TestCase):
    def test_quarterly_gdp_per_country(self):
        answer = ("DATAFLOW,COUNTRY,INDICATOR,TIME_PERIOD,OBS_VALUE\n"
                  "x,MYS,B1GQ,2026-Q1,480000\nx,MYS,B1GQ,2025-Q4,470000\n")
        with mock.patch.object(fetch_data, "http_get", return_value=answer) as http_get:
            batch = fetch_data.fetch_imf_qnea(["MYS"])
        self.assertIn("/IMF.STA,QNEA/MYS.B1GQ.Q.NSA.XDC.Q?", http_get.call_args.args[0])
        self.assertEqual(batch["MYS"], [("2025-10-01", 470000.0), ("2026-01-01", 480000.0)])


class FetchImfMoneyTest(unittest.TestCase):
    def test_broad_money_per_country(self):
        answer = ("DATAFLOW,COUNTRY,INDICATOR,UNIT,FREQUENCY,TIME_PERIOD,OBS_VALUE\n"
                  "x,MYS,BM_MAI,XDC,M,2026-M08,2478359773051.9\nx,MYS,BM_MAI,XDC,M,2026-M07,2470000000000\n")
        with mock.patch.object(fetch_data, "http_get", return_value=answer) as http_get:
            batch = fetch_data.fetch_imf_money(["MYS"])
        self.assertIn("/IMF.STA,MFS_MA/MYS.BM_MAI.XDC.M?", http_get.call_args.args[0])
        self.assertEqual(batch["MYS"], [("2026-07-01", 2470000000000.0), ("2026-08-01", 2478359773051.9)])


class PinkSheetTest(unittest.TestCase):
    """The World Bank's Pink Sheet, parsed from a small saved workbook (see tests/fixtures)."""

    SAMPLE = (Path(__file__).parent / "fixtures" / "pink_sheet_sample.xlsx").read_bytes()
    PAGE = ('<a href="https://thedocs.worldbank.org/en/doc/abc-0050012026/related/CMO-Historical-Data-Annual.xlsx">'
            'Annual</a> <a href="https://thedocs.worldbank.org/en/doc/abc-0050012026/related/'
            'CMO-Historical-Data-Monthly.xlsx">Monthly prices</a>')

    def test_columns_become_series_named_by_their_header(self):
        prices = fetch_data.parse_pink_sheet(self.SAMPLE)
        self.assertEqual(set(prices), {"Crude oil, Brent", "Gold", "Silver"})  # Silver is an inline string
        self.assertEqual(prices["Crude oil, Brent"][-1], ("2026-09-01", 116.8))

    def test_no_price_marker_is_left_out(self):
        gold = fetch_data.parse_pink_sheet(self.SAMPLE)["Gold"]
        self.assertEqual(gold, [("2026-07-01", 4073.0), ("2026-09-01", 4319.0)])  # "…" in August

    def test_monthly_file_is_found_on_the_overview_page(self):
        self.assertEqual(fetch_data.find_pink_sheet_url(self.PAGE),
                         "https://thedocs.worldbank.org/en/doc/abc-0050012026/related/CMO-Historical-Data-Monthly.xlsx")
        with self.assertRaises(ValueError):
            fetch_data.find_pink_sheet_url("<html>No links today</html>")

    def test_unknown_sheet_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "No sheet named"):
            fetch_data.read_xlsx_rows(self.SAMPLE, "Annual Prices")

    def test_fetch_returns_only_the_asked_commodities(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.PAGE), \
                mock.patch.object(fetch_data, "http_get_bytes", return_value=self.SAMPLE) as get_bytes:
            batch = fetch_data.fetch_pink_sheet(["Gold", "Platinum"])
        self.assertEqual(set(batch), {"Gold"})  # Platinum is missing, so fetch_source reports it
        self.assertTrue(get_bytes.call_args.args[0].endswith("CMO-Historical-Data-Monthly.xlsx"))


class MofJgbTest(unittest.TestCase):
    """JGB yields from Japan's Ministry of Finance, parsed from saved sample files."""

    # Shaped like the real files: title line, header, "-" for missing, and (in the
    # current-month file) a note line at the end that is not data.
    HISTORICAL = ("Interest Rate,,,,(Unit : %)\n"
                  "Date,1Y,2Y,10Y,40Y\n"
                  "1999/12/30,0.1,0.2,1.7,-\n"
                  "2026/9/30,1.684,1.952,3.057,4.1\n")
    CURRENT = ("Interest Rate (October 2026),,,,(Unit : %)\n"
               "Date,1Y,2Y,10Y,40Y\n"
               "2026/9/30,1.7,1.95,3.06,4.1\n"
               "2026/10/1,1.668,1.939,3.092,4.125\n"
               '"  �If you cannot download the latest csv data, please clear the cache"\n')

    def test_parses_dates_and_skips_missing_values_and_notes(self):
        parsed = fetch_data.parse_mof_csv(self.HISTORICAL)
        self.assertEqual(set(parsed), {"1Y", "2Y", "10Y", "40Y"})
        self.assertEqual(parsed["10Y"], [("1999-12-30", 1.7), ("2026-09-30", 3.057)])
        self.assertEqual(parsed["40Y"], [("2026-09-30", 4.1)])  # "-" in 1999 is dropped
        self.assertEqual(len(fetch_data.parse_mof_csv(self.CURRENT)["2Y"]), 2)  # note line ignored

    def test_file_without_header_is_an_error(self):
        with self.assertRaises(ValueError):
            fetch_data.parse_mof_csv("<html>Maintenance</html>")

    def test_current_month_is_merged_on_top_of_history(self):
        with mock.patch.object(fetch_data, "http_get", side_effect=[self.HISTORICAL, self.CURRENT]) as http_get:
            batch = fetch_data.fetch_mof_jgb(["10Y", "7Y"])
        self.assertEqual(batch["10Y"], [("1999-12-30", 1.7), ("2026-09-30", 3.06), ("2026-10-01", 3.092)])
        self.assertNotIn("7Y", batch)  # unknown maturity: left out, so fetch_source reports it
        self.assertTrue(all(call.kwargs["errors"] == "replace" for call in http_get.call_args_list))


class FetchBojTest(unittest.TestCase):
    def test_months_become_dates_and_missing_values_are_dropped(self):
        answer = {"STATUS": 200, "RESULTSET": [{"SERIES_CODE": "PR1", "VALUES": {
            "SURVEY_DATES": [202609, 202610], "VALUES": [None, 472.2]}}]}
        with mock.patch.object(fetch_data, "http_get", return_value=json.dumps(answer)):
            self.assertEqual(fetch_data.fetch_boj(["PR1"]), {"PR1": [("2026-10-01", 472.2)]})

    def test_error_status_fails_the_series(self):
        answer = {"STATUS": 400, "MESSAGE": "bad code"}
        with mock.patch.object(fetch_data, "http_get", return_value=json.dumps(answer)):
            batch, errors = fetch_source("boj", ["PR1"])
        self.assertEqual(batch, {})
        self.assertIn("bad code", errors["PR1"])


class FetchGetDeployingTest(unittest.TestCase):
    CSV = ("gpu_slug,date,billing_type,provider_median_price\n"
           "nvidia-h100,2026-12-07,ON_DEMAND,3.81\n"
           "nvidia-h100,2026-12-07,SPOT,2.00\n"
           "nvidia-a100,2026-12-07,ON_DEMAND,1.95\n")

    def test_only_on_demand_prices_of_the_asked_gpu(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.CSV):
            batch = fetch_data.fetch_getdeploying(["nvidia-h100"])
        self.assertEqual(batch, {"nvidia-h100": [("2026-12-07", 3.81)]})

    def test_unknown_gpu_is_reported(self):
        with mock.patch.object(fetch_data, "http_get", return_value=self.CSV):
            _, errors = fetch_source("getdeploying", ["nvidia-h999"])
        self.assertIn("nvidia-h999", errors)


class ExtendWithPreviousTest(unittest.TestCase):
    PREVIOUS = {"panels": [{"series": [
        {"key": "gpu", "data": [["2025-01-06", 2.5], ["2025-01-13", 2.6]]},
        {"key": "rate", "data": [["2025-01-06", 1.0]]},
        {"ref": "gpu"},
    ]}]}
    SERIES = [Series("gpu", "GPU", "getdeploying", "nvidia-h100"), Series("rate", "R", "fred", "DGS10")]

    def test_old_points_are_kept_and_new_values_win(self):
        observations = {"gpu": [("2025-01-13", 2.7), ("2025-01-20", 2.8)], "rate": [("2025-01-20", 4.0)]}
        extend_with_previous(self.SERIES, observations, self.PREVIOUS)
        self.assertEqual(observations["gpu"], [("2025-01-06", 2.5), ("2025-01-13", 2.7), ("2025-01-20", 2.8)])
        self.assertEqual(observations["rate"], [("2025-01-20", 4.0)])  # full history: never merged

    def test_failed_series_and_first_run_are_left_alone(self):
        observations: dict = {}
        extend_with_previous(self.SERIES, observations, self.PREVIOUS)
        self.assertEqual(observations, {})
        extend_with_previous(self.SERIES, observations, None)
        self.assertEqual(observations, {})


class FetchRecessionsTest(unittest.TestCase):
    def test_us_dates_fall_back_to_previous_run_when_fred_fails(self):
        def fred_down(series_id):
            raise TimeoutError("down")

        previous = {"recessions": {"us": [["2020-03-01", "2020-05-01"]]}}
        with mock.patch.object(fetch_data, "fetch_fred", fred_down), \
                contextlib.redirect_stdout(io.StringIO()):  # silence the expected FAIL line
            recessions = fetch_data.fetch_recessions(previous)
        self.assertEqual(recessions["us"], [["2020-03-01", "2020-05-01"]])
        self.assertIn(["2020-01-01", "2020-07-01"], recessions["euro_area"])


class SourceUrlTest(unittest.TestCase):
    def test_links_point_to_the_series_page(self):
        self.assertEqual(source_url(Series("x", "X", "fred", "DGS10")),
                         "https://fred.stlouisfed.org/series/DGS10")
        self.assertEqual(source_url(Series("x", "X", "ecb", "EXR/D.USD.EUR.SP00.A")),
                         "https://data.ecb.europa.eu/data/datasets/EXR/EXR.D.USD.EUR.SP00.A")
        self.assertEqual(source_url(Series("x", "X", "statbank", "PRIS01?VAREGR=000000&ENHED=300")),
                         "https://www.statistikbanken.dk/PRIS01")
        self.assertEqual(source_url(Series("x", "X", "bis", "WS_XRU/D.ID.IDR.A")),
                         "https://data.bis.org/topics/XRU")
        self.assertEqual(source_url(Series("x", "X", "oecd", "CLI/CCICP/DEU")),
                         "https://data-explorer.oecd.org/vis?df[ds]=dsDisseminateFinalDMZ"
                         "&df[id]=DSD_STES%40DF_CLI&df[ag]=OECD.SDD.STES")

    def test_derived_series_have_no_link(self):
        self.assertIsNone(source_url(Series("x", "X", "derived", ("a", "b"), "spread")))


class ReusePreviousDataTest(unittest.TestCase):
    TODAY = "2026-10-07"

    def payload_for(self, observations: dict, errors: dict) -> dict:
        panel = Panel("p", "us", "Test", "%", "Beskrivelse",
                      (Series("ok", "OK", "fred", "A"), Series("flaky", "Flaky", "fred", "B")))
        return build_payload([panel], observations, errors, today=self.TODAY)

    def previous_run(self) -> dict:
        previous = self.payload_for({"ok": [("2026-08-01", 1.0)], "flaky": [("2026-08-01", 2.0)]}, {})
        previous["generatedAt"] = "2026-10-06T06:00:00+00:00"
        return previous

    def test_failed_series_gets_previous_data_with_its_fetch_time(self):
        payload = self.payload_for({"ok": [("2026-09-01", 1.5)]}, {"flaky": "TimeoutError: x"})
        reused = reuse_previous_data(payload, self.previous_run(), self.TODAY)
        ok, flaky = payload["panels"][0]["series"]
        self.assertEqual(reused, ["flaky"])
        self.assertEqual(flaky["data"], [["2026-08-01", 2.0]])
        self.assertEqual(flaky["error"], "TimeoutError: x")  # the failure stays visible
        self.assertEqual(flaky["fallbackFrom"], "2026-10-06T06:00:00+00:00")
        self.assertEqual(ok["data"], [["2026-09-01", 1.5]])  # fresh data is never overwritten
        self.assertIsNone(ok["fallbackFrom"])

    def test_fallback_keeps_the_original_fetch_time_across_runs(self):
        previous = self.previous_run()
        previous["panels"][0]["series"][1]["fallbackFrom"] = "2026-10-01T06:00:00+00:00"
        payload = self.payload_for({"ok": [("2026-09-01", 1.5)]}, {"flaky": "TimeoutError: x"})
        reuse_previous_data(payload, previous, self.TODAY)
        self.assertEqual(payload["panels"][0]["series"][1]["fallbackFrom"], "2026-10-01T06:00:00+00:00")

    def test_previous_data_keeps_the_series_own_delay(self):
        panel = Panel("p", "us", "Test", "%", "Beskrivelse",
                      (Series("slow", "Slow", "bis", "Q", max_age_days=365),))
        quarterly = [("2025-10-01", 1.0), ("2026-01-01", 1.0)]
        previous = build_payload([panel], {"slow": quarterly}, {}, today=self.TODAY)
        previous["generatedAt"] = "2026-10-06T06:00:00+00:00"
        payload = build_payload([panel], {}, {"slow": "TimeoutError: x"}, today=self.TODAY)
        reuse_previous_data(payload, previous, self.TODAY)
        self.assertFalse(payload["panels"][0]["series"][0]["stale"])

    def test_references_are_left_alone(self):
        panel = Panel("p", "us", "Test", "%", "Beskrivelse", (Series("ok", "OK", "fred", "A"), Ref("ok", "Kopi")))
        payload = build_payload([panel], {"ok": [("2026-09-01", 1.5)]}, {}, today=self.TODAY)
        self.assertEqual(reuse_previous_data(payload, self.previous_run(), self.TODAY), [])
        self.assertEqual(payload["panels"][0]["series"][1], {"ref": "ok", "label": "Kopi"})

    def test_without_previous_data_the_series_stays_empty(self):
        payload = self.payload_for({"ok": [("2026-09-01", 1.5)]}, {"flaky": "TimeoutError: x"})
        self.assertEqual(reuse_previous_data(payload, None, self.TODAY), [])
        self.assertEqual(payload["panels"][0]["series"][1]["data"], [])


class DataFileTest(unittest.TestCase):
    def test_written_file_can_be_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data.js"
            write_data_js({"generatedAt": "x", "panels": []}, path)
            self.assertEqual(load_previous_payload(path), {"generatedAt": "x", "panels": []})

    def test_missing_or_corrupt_file_gives_none(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data.js"
            self.assertIsNone(load_previous_payload(path))
            path.write_text("window.MACRO_DATA = {broken", encoding="utf-8")
            self.assertIsNone(load_previous_payload(path))


if __name__ == "__main__":
    unittest.main()
