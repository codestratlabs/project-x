# Classifier bake-off, 2026-12-12

Sites: 869 labelled by govportal; 20 left out (12 govportal: not settled, 8 govportal: covered by the main pipeline (SEC)); 0 probe crashes; **849 scored**.
Label groups: skip 207, platform 204, api 164, blocked 129, search 108, bulk 37.

Probe: 4646 requests (3967 from the cache), 4.0 min. Answers to the link: 2xx 583, 3xx 16, 4xx 43, 5xx 2, no answer 205.

**Rules** settled 395 of 849 (47%) with no model; right on 258 of them (65%); right route (platform / write a spec / park) on 302 (76%).
Settled as: blocked 197, platform 131, skip 57, api 10.

Network: 16 sites could not be looked up from this machine (our DNS server failing) and 27 gave no answer (timeouts, dropped connections); their verdicts may reflect this network rather than the site.
robots.txt: 53 sites parked because of robots.txt (it answered 401/403/429 or disallows the page) are ones govportal reads, mostly through published APIs, which govportal exempts from robots.txt and we do not.

