"""cppgraph - compiler-accurate C++ call graph for AI assistants.

Everything runs inside the Python process: libclang is loaded as a DLL, so in
environments where only python.exe has transparent decryption rights, the
indexer still sees plaintext source.
"""

__version__ = "0.1.5"
