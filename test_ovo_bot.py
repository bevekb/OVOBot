"""Run with: python3 -m unittest"""
import json
import unittest
from datetime import datetime, timedelta, timezone

import ovo_bot as d

NOW = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)
NO_NEWS = "<rss><channel/></rss>"


def tm_event(city="Toronto", start="2027-06-02T00:00:00Z", onsale="2027-01-15T15:00:00Z"):
    return {"id": city, "title": "Drake", "url": f"https://tm/{city}", "timeZone": "America/Toronto",
            "dates": {"startDate": start, "onsaleDate": onsale}, "venue": {"city": city, "name": "Arena"}}


def tm_page(*events):
    name = 'artistEvents({"artistId":"%s","page":0})' % d.TICKETMASTER_ID
    data = {"props": {"pageProps": {"initialReduxState": {"api": {"queries": {
        name: {"data": {"events": list(events)}}}}}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


def ln_page(*events):
    blocks = "".join(f'<script type="application/ld+json">{json.dumps(e)}</script>' for e in events)
    return d.LIVENATION_ID + (blocks or "There are no upcoming shows.")


def ln_event(city, start, status="EventScheduled"):
    return {"@type": "MusicEvent", "startDate": start, "eventStatus": f"https://schema.org/{status}",
            "url": "https://ln/x", "location": {"name": "Arena", "address": {"addressLocality": city}}}


def news(*items):
    rows = "".join(f"<item><title>{t} - {o}</title><link>https://n/{i}</link><source>{o}</source>"
                   f"<pubDate>Sun, 10 Jan 2027 11:00:00 GMT</pubDate></item>"
                   for i, (t, o) in enumerate(items))
    return f"<rss><channel>{rows}</channel></rss>"


class Bot(unittest.TestCase):
    def setUp(self):
        self.state, self.sent = {}, []
        self.pages = {d.TICKETMASTER: tm_page(), d.LIVENATION: ln_page(),
                      d.OFFICIAL: "Drake Related", d.NEWS: NO_NEWS}

    def run_check(self, now=NOW, send=None):
        self.sent.clear()
        d.check(self.state, now, get=lambda u: self.pages[u],
                send=send or (lambda t, m, *a: self.sent.append((t, m))), log=lambda *_: None)
        return [t for t, _ in self.sent]

    def test_quiet_when_nothing_is_listed(self):
        self.assertEqual(self.run_check(), [])

    def test_new_show_alerts_once_then_again_when_sale_opens(self):
        self.pages[d.TICKETMASTER] = tm_page(tm_event())
        self.pages[d.LIVENATION] = ln_page(ln_event("Toronto", "2027-06-01T20:00:00-04:00"))
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])  # one show, two sites
        self.assertIn("On sale", self.sent[0][1])
        self.assertEqual(self.run_check(), [])
        self.assertEqual(self.run_check(NOW + timedelta(days=5, hours=4)), ["DRAKE TICKETS ON SALE NOW"])
        self.assertEqual(self.run_check(NOW + timedelta(days=5, hours=5)), [])

    def test_mixed_sale_times_are_described_correctly(self):
        self.pages[d.TICKETMASTER] = tm_page(tm_event(onsale="2027-01-01T15:00:00Z"), tm_event("Chicago"))
        self.run_check()
        self.assertIn("Some tickets are on sale now. Next sale", self.sent[0][1])

    def test_added_dates_alert_again(self):
        self.pages[d.TICKETMASTER] = tm_page(tm_event())
        self.run_check()
        self.pages[d.TICKETMASTER] = tm_page(tm_event(), tm_event("Chicago"))
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])

    def test_past_shows_are_ignored(self):
        self.pages[d.LIVENATION] = ln_page(ln_event("Cary", "2026-12-05", "EventCompleted")) + "no upcoming shows"
        self.assertEqual(self.run_check(), [])

    def test_failed_push_is_retried(self):
        self.pages[d.TICKETMASTER] = tm_page(tm_event())

        def offline(*_):
            raise OSError("offline")
        with self.assertRaises(OSError):
            self.run_check(send=offline)
        self.assertEqual(self.run_check(), ["DRAKE TOUR: 1 new show listed"])

    def test_one_broken_source_does_not_stop_the_rest_and_warns_once(self):
        self.pages[d.TICKETMASTER] = "blocked"
        self.pages[d.LIVENATION] = ln_page(ln_event("Toronto", "2027-06-01T20:00:00-04:00"))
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
