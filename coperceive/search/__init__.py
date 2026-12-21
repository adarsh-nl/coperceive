# SPDX-License-Identifier: Apache-2.0
"""Scene search: an index of prepared scenes and a small query language over it.

``coperceive.search.language`` parses a query, ``coperceive.search.index`` builds and
reads the index, and ``coperceive.search.evaluate`` answers a query from it. Which agents
are at a sample follows the exact-time rule of ``coperceive.query``: the index builder reads
it from the pose table, and a test holds the two equal.
"""
