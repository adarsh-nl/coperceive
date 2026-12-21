# SPDX-License-Identifier: Apache-2.0
"""Scene search: an index of prepared scenes and a small query language over it.

``coperceive.search.language`` parses a query, ``coperceive.search.index`` builds and
reads the index, and ``coperceive.search.evaluate`` answers a query from it. Time lookups
go through ``coperceive.query``; this package adds no time rule of its own.
"""
