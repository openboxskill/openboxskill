# Android Message Actions

Long-pressing any incoming or outgoing message opens a compact action menu with
Copy and Quote. Copy writes only the message body to the Android clipboard.

Quote keeps the selected message in a dismissible preview above the composer.
The next outgoing message includes the quoted text in its encrypted payload so
Bigbox receives the reference, while the local bubble renders the quote as a
two-line inset. Failed sends restore both the draft and quote selection.
