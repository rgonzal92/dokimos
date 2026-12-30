# 9. Isolate PDF text extraction

PDF checks can count pages or extract one page without an interactive
terminal. The launcher reads one bounded snapshot from an absolute regular
file and sends it over stdin. It verifies mount, network and process
namespace isolation before sending the document. The parser runs under
Bubblewrap, seccomp and resource limits.

Encrypted documents, malformed files and out-of-range pages fail closed.
The two parser calls share one deadline and output budget. Extracted text
passes through redaction and is marked as untrusted evidence. Use the
original PDF for visual layout checks.
