"""Money, through Appmax.

Appmax is not a gateway that mails you a key. You publish an *application* in
its Appstore, a store *installs* that application, and the installation is what
issues the credentials that can charge a card. So this package holds two things
that look alike and are not: the installation flow, which runs once per store
and speaks with the app's own credentials, and the transactional calls, which
run per checkout and speak with the store's.
"""
