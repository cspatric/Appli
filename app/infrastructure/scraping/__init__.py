"""Opening a link the way a reader would, and refusing the ones we should not.

The only outbound requests in this application to an address a user chose live
here. ``addresses`` holds the rule about which ones are allowed;
``playwright_fetcher`` drives the browser that honours it.
"""
