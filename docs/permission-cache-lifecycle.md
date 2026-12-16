# Bounded permission cache lifetime

Permission cache expiry used wall time and expired entries stayed in memory.
Use monotonic time for the existing300-second lifetime so system-clock changes
cannot extend cached grants or prematurely expire them. Reclaim expired entries
on valid-credential lookup and cacheable-result storage, under the existing lock.
An inactive cache needs no cleanup timer and is still bounded by its entry cap.

Limit to4096 entries with LRU eviction; cache hits promote an entry without
extending its deadline. Replacement of the same resource uses its existing slot.
Eviction causes a provider recheck, not access permission, data deletion or a
change to stored credentials. A slow probe does not insert an already-expired
decision. The result of that completed live probe is still returned normally.

Keep credential fingerprints, user/source/resource keys, unavailable-not-cached
policy and token-refresh retry behavior. No DB/schema/settings migration or new
background job is needed. Tests cover clock jumps, expiry, LRU replacement,
capacity under concurrent probes and slow responses.

4096 is an entry-count limit, not a precise byte limit for every Python object.
Cache pressure may add free permission API checks. Existing same-token remote
permission changes still use the configured300-second TTL. HTTP request budgets,
Google paid-indexing hold and all synchronization/posting settings are unchanged.
