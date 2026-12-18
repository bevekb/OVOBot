"""Run with: python3 -m unittest"""
import json
import unittest
from datetime import datetime, timedelta, timezone

import ovo_bot as d

NOW = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)
NO_NEWS = "<rss><channel/></rss>"


def ln_page(*events):
    """events: (city, start, presale, onsale) laid out the way Live Nation's page does it."""
    ld, data = "", []
    for city, start, presale, onsale in events:
        ld += '<script type="application/ld+json">%s</script>' % json.dumps({
            "@type": "MusicEvent", "startDate": start, "eventStatus": "https://schema.org/EventScheduled",
            "url": f"https://ln/event/{city}/drake",
            "location": {"name": "Arena", "address": {"addressLocality": city}}})
        data.append({"event_data_type": "discovery", "discovery_id": city, "url": f"https://tm/{city}",
                     "sales_start_datetime_utc": onsale,
                     "presales": [{"start_datetime_utc": presale}] if presale else []})
    text = '7:["x",{"events":%s}]' % json.dumps(data, separators=(",", ":"))
    half = len(text) // 2  # the real page splits this data across script tags
    push = "".join(f"<script>self.__next_f.push({json.dumps([1, t])})</script>"
                   for t in (text[:half], text[half:]))
    return d.LIVENATION_ID + ld + push + ("" if events else "There are no upcoming shows.")


TORONTO = ("Toronto", "2027-06-01T20:00:00-04:00", "2027-01-13T15:00:00Z", "2027-01-15T15:00:00Z")
CHICAGO = ("Chicago", "2027-06-05T20:00:00-05:00", None, "2027-01-01T15:00:00Z")


def news(*items):
    rows = "".join(f"<item><title>{t} - {o}</title><link>https://n/{i}</link><source>{o}</source>"
                   f"<pubDate>Sun, 10 Jan 2027 11:00:00 GMT</pubDate></item>"
                   for i, (t, o) in enumerate(items))
    return f"<rss><channel>{rows}</channel></rss>"


class Bot(unittest.TestCase):
    def setUp(self):
        self.state, self.sent = {}, []
        self.pages = {d.LIVENATION: ln_page(),
                      d.OFFICIAL: "Drake Related", d.NEWS: NO_NEWS}

    def run_check(self, now=NOW, send=None):
        self.sent.clear()
        d.check(self.state, now, get=lambda u: self.pages[u],
                send=send or (lambda t, m, *a: self.sent.append((t, m))), log=lambda *_: None)
        return [t for t, _ in self.sent]

    def test_quiet_when_nothing_is_listed(self):
        self.assertEqual(self.run_check(), [])

    def test_alerts_for_listing_then_presale_then_sale(self):
        self.pages[d.LIVENATION] = ln_page(TORONTO)
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])
        self.assertIn("Presale: ", self.sent[0][1])
        self.assertEqual(self.state["shows"]["2027-06-01|toronto"]["url"], "https://tm/Toronto")
        self.assertEqual(self.run_check(), [])
        self.assertEqual(self.run_check(NOW + timedelta(days=3, hours=4)), ["DRAKE PRESALE IS OPEN"])
        self.assertEqual(self.run_check(NOW + timedelta(days=5, hours=4)), ["DRAKE TICKETS ON SALE NOW"])
        self.assertEqual(self.run_check(NOW + timedelta(days=5, hours=5)), [])

    def test_mixed_sale_times_are_described_correctly(self):
        self.pages[d.LIVENATION] = ln_page(TORONTO, CHICAGO)
        self.run_check()
        self.assertIn("open now for some shows", self.sent[0][1])

    def test_sale_time_added_later(self):
        self.pages[d.LIVENATION] = ln_page(TORONTO[:2] + (None, None))
        self.run_check()
        self.assertIn("aren't listed yet", self.sent[0][1])
        self.pages[d.LIVENATION] = ln_page(TORONTO)
        self.assertEqual(self.run_check(), [])
        self.assertEqual(self.run_check(NOW + timedelta(days=3, hours=4)), ["DRAKE PRESALE IS OPEN"])

    def test_added_dates_alert_again(self):
        self.pages[d.LIVENATION] = ln_page(TORONTO)
        self.run_check()
        self.pages[d.LIVENATION] = ln_page(TORONTO, CHICAGO)
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])

    def test_past_shows_are_ignored(self):
        self.pages[d.LIVENATION] = ln_page(("Cary", "2026-12-05", None, None)) + "no upcoming shows"
        self.assertEqual(self.run_check(), [])

    def test_failed_push_is_retried(self):
        self.pages[d.LIVENATION] = ln_page(TORONTO)

        def offline(*_):
            raise OSError("offline")
        with self.assertRaises(OSError):
            self.run_check(send=offline)
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])

    def test_one_broken_source_does_not_stop_the_rest_and_warns_once(self):
        self.pages[d.OFFICIAL] = "blocked"
        self.pages[d.LIVENATION] = ln_page(TORONTO)
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])
        titles = [t for i in range(1, 60) for t in self.run_check(NOW + timedelta(minutes=5 * i))]
        self.assertEqual(titles, ["OVO Bot needs a look"])

    def test_news_needs_two_outlets_and_alerts_once(self):
        self.pages[d.NEWS] = news(("Drake Announces 2027 Tour Dates", "Billboard"))
        self.assertEqual(self.run_check(), [])
        self.pages[d.NEWS] = news(("Drake Announces 2027 Tour Dates", "Billboard"),
                                  ("Drake Unveils World Tour", "Variety"))
        self.assertEqual(self.run_check(), ["Drake tour news just broke"])
        self.assertEqual(self.run_check(), [])

    def test_other_drakes_and_speculation_are_ignored(self):
        self.pages[d.NEWS] = news(
            ("Drake White Announces 17-Date Firestarters Tour", "A"),
            ("Drake Milligan Announces 2027 Tour Dates", "B"),
            ("Is Drake going on a tour in 2027?", "C"),
            ("Drake's 2027 World Tour: Everything We Know So Far", "D"),
            ("Drake Theatre Announces Fall Production, Tickets On Sale Now", "E"))
        self.assertEqual(self.run_check(), [])

    def test_official_site_mention(self):
        self.pages[d.OFFICIAL] = 'Drake Related <a href="/pages/tour">Tour</a>'
        self.assertEqual(self.run_check(), ["Drake's official site now mentions a tour"])
        self.assertEqual(self.run_check(), [])


if __name__ == "__main__":
    unittest.main()
