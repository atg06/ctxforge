"""Code synonym / concept lexicon (OZ-010).

Hand-compiled groups of words that mean (almost) the same thing in software
("login / signin / authenticate / auth / logon"). Used to expand queries: every
synonym of a query word is added with a reduced weight (default 0.5).

Matching works on stemmed words, and multi-word members ("sign in", "time to
live") match contiguous word sequences in the query, stopwords included.
Public API: :func:`expand`, :func:`groups_for`, :func:`related`, ``GROUPS``.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Iterable, Optional

_RAW = """
# --- identity & access
login, log in, signin, sign in, logon, log on, sign on, authenticate, authentication, auth, signon
logout, log out, signout, sign out, logoff, log off, deauthenticate
register, signup, sign up, enroll, enrol, subscribe, onboard
user, account, principal, member, profile, identity, username
password, passwd, passphrase, secret, credential, credentials, pwd
permission, role, acl, authorize, authorise, authorization, privilege, entitlement, grant, access control
token, jwt, bearer, session id, access token, api key
session, context, state, conversation
encrypt, cipher, encipher, seal, scramble
decrypt, decipher, unseal, unscramble
hash, digest, checksum, fingerprint, crc, hmac
sign, signature, certify, attest
verify, validate, check, assert, ensure, confirm, sanitize, sanitise
certificate, cert, x509, tls certificate, pem
ssl, tls, https, secure socket, secure connection
salt, nonce, pepper, iv, initialization vector
random, rand, rng, shuffle, entropy, nondeterministic, uuid, guid
ban, block, blacklist, denylist, deny
allow, whitelist, allowlist, permit, approve
# --- crud / lifecycle verbs
remove, delete, erase, drop, unlink, destroy, purge, discard, rm, wipe, clear out
create, make, build, construct, generate, instantiate, spawn, produce, new
init, initialize, initialise, setup, set up, bootstrap, prepare, start up
fetch, get, retrieve, load, read, obtain, pull, acquire, lookup, look up
save, store, persist, write, dump, commit, flush, record, keep
update, modify, change, edit, alter, mutate, patch, amend, revise
add, append, insert, push, attach, include, put, enqueue, register
find, search, locate, query, seek, scan, discover, match, look for
list, enumerate, iterate, walk, traverse, loop, scan through, each
copy, clone, duplicate, replicate, mirror, deepcopy, shallow copy
move, rename, relocate, transfer, shift
merge, combine, join, concatenate, concat, union, unify, coalesce, fuse
split, divide, partition, separate, tokenize, break up, chunk, segment
sort, order, rank, arrange, sorted, sequence
filter, select, where, exclude, include only, grep, screen
count, tally, total, number of, how many, frequency, occurrences
sum, add up, accumulate, aggregate, reduce, fold, total up
compare, diff, difference, equal, equality, equals, match up, contrast, distinguish
replace, substitute, swap, overwrite, supersede
reset, restore, revert, rollback, undo, roll back, reinitialize
open, begin, start, launch, run, boot, kick off, initiate
close, end, stop, finish, terminate, shutdown, shut down, halt, quit, exit
pause, suspend, hold, freeze, wait, sleep, block until
resume, continue, unpause, wake, restart, reopen
enable, activate, turn on, switch on, allow, toggle on
disable, deactivate, turn off, switch off, toggle off, inactive
register, subscribe, listen, hook, bind, connect, attach handler
unregister, unsubscribe, unbind, detach, disconnect, unhook
send, emit, dispatch, transmit, post, publish, deliver, broadcast, notify, fire, trigger
receive, accept, recv, collect, consume, ingest, subscribe to
call, invoke, execute, run, apply, perform, trigger, evaluate
return, yield, produce, give back, result, output, emit
wait, block, await, join thread, sleep until, poll
check, test, inspect, examine, probe, verify
convert, cast, transform, translate, coerce, map, change type, adapt
format, render, display, show, print, present, stringify, pretty print, pretty
parse, decode, deserialize, deserialise, unmarshal, unmarshall, interpret, read in, loads, decipher text
serialize, serialise, encode, marshal, marshall, dumps, pickle, stringify, flatten out
pretty print, indent, format nicely, pprint, prettify, beautify, human readable, pretty
indent, indentation, tab, whitespace, leading spaces
minify, compact, compress, shrink, condense, squeeze
compress, zip, deflate, gzip, pack, archive, shrink, bz2, lzma
decompress, unzip, inflate, gunzip, unpack, extract, expand
escape, quote, percent encode, urlencode, url encode, encode special characters, sanitize
unescape, unquote, percent decode, urldecode, url decode, decode special characters
trim, strip, chomp, cut, clip, truncate, shorten
pad, fill, justify, align, ljust, rjust, zfill
repeat, loop, iterate, cycle, again, recurring
# --- errors & logging
error, exception, fail, failure, fault, bug, problem, crash, issue, mistake
raise, throw, signal error, error out, abort
catch, handle, except, rescue, trap, intercept
warn, warning, caution, deprecate, deprecation, notice
log, logger, logging, record, trace, journal, audit, syslog
debug, trace, diagnose, troubleshoot, verbose, inspect
info, information, notice, message
message, msg, text, note, notification, alert, event
timeout, time out, expire, expiry, expiration, expires, ttl, max age, time to live, deadline, lifetime, stale, expired
retry, backoff, reattempt, try again, back off, resilience, exponential backoff, repeat on failure
fallback, default, backup, failover, alternative, graceful
cancel, abort, interrupt, kill, terminate, stop early, revoke, withdraw
panic, fatal, critical, die, abort, unrecoverable
assert, invariant, precondition, contract, guard, require
invalid, illegal, malformed, bad, wrong, incorrect, corrupt, broken
missing, absent, not found, notfound, nonexistent, undefined, lacking, 404
duplicate, dup, repeated, redundant, dedupe, deduplicate, unique
conflict, clash, collision, contention, race
success, ok, succeed, passed, done, completed, complete
status, state, condition, health, progress, phase
exit code, return code, errno, status code, retcode
stack trace, traceback, backtrace, call stack, stacktrace, frames
# --- caching & performance
cache, memo, memoize, memoise, lru, lookaside, cached, memoization
evict, invalidate, expire cache, purge cache, flush cache, drop cache, clear cache
buffer, queue, backlog, pipeline, fifo, deque, ring buffer, channel
queue, fifo, enqueue, dequeue, job queue, task queue, line
stack, lifo, push pop, call stack
lock, mutex, semaphore, critical section, synchronize, synchronise, exclusive, guard, rlock
unlock, release, free, relinquish, let go
thread, worker, concurrent, concurrency, parallel, multithread, multithreading, threading
process, subprocess, fork, spawn, child process, popen, exec
async, asynchronous, coroutine, nonblocking, non blocking, await, future, promise, task
sync, synchronous, blocking, serial
pool, reuse, recycle, pooling, connection pool, thread pool
batch, bulk, group, chunk, multiple, many
stream, iterate lazily, generator, incremental, lazy, pipe, flow
lazy, deferred, on demand, just in time, jit, lazily
throttle, rate limit, ratelimit, limit, quota, cap, debounce, slow down
optimize, optimise, speed up, accelerate, tune, performance, faster, improve
benchmark, profile, timing, measure, time it, perf, stopwatch, timeit
size, length, len, count, capacity, dimensions, extent, magnitude, number of items
limit, max, maximum, upper bound, ceiling, cap, bound, at most
min, minimum, lower bound, floor, at least, smallest, lowest
default, fallback value, initial value, preset, standard, builtin
# --- config & environment
config, configuration, settings, options, preferences, conf, setup file, cfg, ini, prefs, params, parameters, properties
environment, env, environ, environment variable, envvar, getenv, process environment
argument, arg, parameter, param, argv, positional, operand, flag, option, switch
command line, cli, argparse, terminal, shell, console, command, cmd, getopt
flag, switch, boolean option, toggle, feature flag, bit
help, usage, manual, man page, docs, documentation, instructions, synopsis
version, release, revision, build number, semver, edition
plugin, extension, addon, add on, module, component, hook, middleware
template, pattern, skeleton, boilerplate, scaffold, stencil, layout
schema, model, structure, definition, spec, specification, shape
profile, preset, template config, persona
install, setup, deploy, provision, bootstrap, ship, roll out, release
uninstall, remove package, teardown, tear down, decommission
dependency, requirement, dependencies, requirements, prerequisite, package, library
import, load module, include, require, bring in, use
export, expose, publish, public api, offer, provide
path, filepath, file path, pathname, location, route, directory path
# --- data structures & types
dict, dictionary, map, hashmap, hash map, hash table, mapping, associative array, lookup table, keyvalue, key value
list, array, sequence, vector, collection, arraylist, items
set, unique collection, hashset, distinct
tuple, pair, record, struct, namedtuple
tree, hierarchy, trie, nested, parent child, branch
graph, network, nodes edges, adjacency, vertices, dag
node, vertex, element, item, entry, cell
edge, link, connection, relation, relationship, arc
key, name, identifier, id, label, handle, tag
value, val, content, data, payload, body
field, attribute, property, member, column, slot
row, record, tuple, entry, line
column, field, attribute, series
table, grid, matrix, sheet, spreadsheet, dataframe
index, offset, position, subscript, cursor, pointer, ordinal
pointer, reference, ref, handle, address, link
iterator, iterable, generator, cursor, enumerator, traversal
counter, tally, count, histogram, frequency table, bag, multiset, word count
ordered dict, ordereddict, insertion order, keep order, remembers order, ordered mapping, sorted dict
default dict, defaultdict, default factory, missing key, autovivification
named tuple, namedtuple, record type, lightweight class, struct like
deque, double ended queue, ring, circular buffer, bounded queue
chain, chainmap, layered mapping, overlay, stacked dicts, scope chain
user dict, userdict, wrapper, proxy, delegate, adapter, facade
heap, priority queue, heapq, min heap, top k
string, str, text, characters, chars, unicode
bytes, binary, octets, raw, bytearray, blob, buffer
char, character, codepoint, letter, glyph, symbol
number, numeric, int, integer, float, decimal, digit
boolean, bool, flag, true false, predicate, truthy
null, none, nil, nothing, empty value, void, undefined, missing
empty, blank, vacant, nothing, zero length, unset
copy, snapshot, freeze, immutable, frozen, readonly, read only, constant
mutable, changeable, modifiable, writable, editable
immutable, constant, frozen, unchangeable, readonly, final, const
type, kind, class, category, sort, variety
class, type, object type, blueprint, struct
object, instance, entity, thing, obj
interface, protocol, abstract class, contract, trait, abc
inherit, extend, subclass, derive, override, superclass, parent class
wrapper, decorator, adapter, proxy, shim, facade, annotation
callback, handler, listener, hook, observer, subscriber, delegate, callable
function, method, routine, procedure, subroutine, func, def, callable
lambda, anonymous function, closure, inline function, arrow function
decorator, wrapper function, annotation, aspect, advice
# --- strings, text & regex
regex, regular expression, pattern, re, regexp, match pattern, glob
glob, wildcard, fnmatch, pattern match, star pattern, path pattern
match, matches, equals, fit, correspond, hit
substring, slice, portion, segment, part, excerpt, subsequence
prefix, startswith, starts with, beginning, leading, head
suffix, endswith, ends with, ending, trailing, tail, extension
lower, lowercase, downcase, casefold, small letters, uncapitalize
upper, uppercase, upcase, capitalize, title case, capital letters, titlecase
reverse, invert, backwards, flip, opposite, mirror, reversed
join, concat, glue, combine strings, implode, concatenate, merge strings
split, explode, tokenize, break apart, separate, delimit, divide string
word, token, term, lexeme, vocabulary
tokenize, lex, lexer, scan, split into tokens, tokenise, lexical analysis
line, row, newline, linefeed, eol, line ending, crlf
newline, linefeed, line break, eol, cr lf, line separator
tab, tabulation, whitespace, indent, spacing
comment, remark, annotation, note, docstring, doc comment
docstring, documentation string, doc, help text, description, javadoc
encoding, charset, codec, utf8, utf 8, unicode encoding, character set
unicode, utf, ucs, wide characters, codepoints, utf 16
template string, f string, interpolate, interpolation, substitute, placeholder, format string, string formatting
escape sequence, backslash, control character, special character, metacharacter
case, capitalization, letter case, casing, uppercase lowercase
sentence, phrase, line of text, paragraph, passage
# --- files, io, system
file, path, fs, filesystem, document, filename, disk file
directory, folder, dir, folders, subdirectory, subdir, listing
read, load file, open for reading, input, scan in, slurp, readlines
write, save file, output, emit to file, dump to file, writelines, put contents
temporary, temp, tmp, scratch, ephemeral, transient, tempfile
exist, exists, present, available, there, isfile, isdir, is present
size, filesize, bytes, length in bytes, disk usage, stat
permission bits, chmod, mode, access rights, file mode, umask
stat, metadata, file info, attributes, properties, fstat
symlink, symbolic link, soft link, shortcut, link, alias, junction
absolute, abspath, full path, resolved, canonical, realpath, normalized
relative, relpath, relative path, from base, rel
basename, filename part, last component, leaf, file name, tail
dirname, parent directory, parent folder, containing directory, head path
extension, suffix, file type, ext, filetype, mime
stdin, standard input, input stream, console input, keyboard
stdout, standard output, output stream, print to console, console output
stderr, standard error, error stream, error output
seek, rewind, reposition, jump, set position, tell
open, fopen, open file, create handle, file handle
mmap, memory map, memory mapped, map file, shared memory
watch, monitor, observe, poll changes, inotify, track changes, notify on change
glob, find files, list files, match files, listdir, scandir, walk directory
mkdir, make directory, create directory, create folder, makedirs, mkdirs
rmdir, remove directory, delete folder, rmtree, remove tree, delete directory
touch, update timestamp, create empty file, mtime update, utime
lockfile, lock file, pid file, pidfile, flock, advisory lock
signal, interrupt, sigint, sigterm, kill signal, posix signal, unix signal
platform, os, operating system, system, windows, linux, unix, posix, host os
hostname, host name, machine name, node name, computer name
cwd, current directory, working directory, pwd, getcwd, current folder
home, home directory, user directory, homedir, expanduser, user home
exit, quit, terminate program, sys exit, end program, bail
# --- time & date
time, date, timestamp, datetime, clock, epoch, moment, instant
now, current time, present, today, current date, right now, utcnow
duration, interval, timedelta, period, span, elapsed, length of time
timezone, tz, utc, offset, zone, gmt, local time
schedule, cron, timer, periodic, recurring, planner, calendar, alarm
delay, sleep, wait, pause, postpone, defer, lag, latency
deadline, due, expiry, cutoff, time limit, until
format date, strftime, date format, format time, date string, render date
parse date, strptime, date parse, read date, parse time, string to date
age, elapsed time, time since, how long ago, seniority, staleness
# --- network / web
http, request, response, client, fetch, web, rest, web request, https request
server, host, daemon, service, listener, backend, endpoint
client, consumer, caller, requester, user agent, agent
url, uri, link, address, href, web address, hyperlink, location
urlparse, parse url, split url, break url, url components, urlsplit, decompose url
urljoin, join url, resolve url, relative url, combine url, absolute url
query string, querystring, url parameters, url params, get parameters, search params, urlencode, form data
endpoint, route, handler, api path, view, url pattern, resource
route, router, dispatch, path match, url routing, mapping, map url
header, headers, http header, metadata header, field line, mime header
cookie, cookies, session cookie, http cookie, set cookie, cookiejar, browser cookie
redirect, forward, moved, 301, 302, location header, follow
status code, response code, http status, 200, error code, status line
get, post, put, delete, http method, verb, request method
proxy, gateway, relay, forward proxy, intermediary, tunnel
socket, connection, sock, tcp, endpoint, stream socket
connect, connection, open connection, dial, establish, join network
listen, bind, accept connections, serve, host, wait for connection
network, net, lan, internet, networking, tcp ip
ip, ip address, ipv4, ipv6, host address, inet
dns, domain name, resolve hostname, hostname lookup, nameserver, getaddrinfo
port, tcp port, service port, socket port, listening port
download, fetch file, retrieve, pull down, get file, save from url
upload, send file, push file, put file, post file, multipart
mime, content type, media type, mimetype, content-type, mime type
multipart, form upload, form data, multipart form, mime multipart, attachments
email, mail, message, smtp, e mail, letter, electronic mail
attachment, attached file, enclosure, mime part, payload, file attachment
recipient, to address, addressee, receiver, destination, to
sender, from address, originator, author, source, from
subject, title, heading, topic, headline
html, markup, web page, dom, webpage, xml, hypertext
xml, markup language, sax, dom tree, element tree, xmlparser
json, javascript object notation, dict format, object notation, web format
csv, comma separated, tabular text, spreadsheet text, delimited, tsv, comma separated values
yaml, yml, yaml file, human readable config, serialization format
sql, database, db, query language, relational, sqlite, rdbms, datastore
database, db, datastore, store, repository, persistence layer, storage
query, select statement, sql query, lookup, search query, retrieval
orm, object relational, model mapper, activerecord, entity mapping, data mapper
transaction, commit, atomic, unit of work, acid, begin commit
migration, schema change, alter table, upgrade schema, db migrate, evolve
index, db index, lookup index, secondary index, btree
connection, db connection, handle, link, session, conn
cursor, db cursor, result pointer, row pointer, iterator over rows
bulk, batch insert, mass, executemany, many rows
webhook, callback url, http callback, push notification, event hook
api, interface, endpoint, service interface, sdk, library interface
rpc, remote call, remote procedure, grpc, jsonrpc, remote invocation
websocket, ws, socket connection, duplex, realtime, full duplex
rest, restful, resource api, http api, web api, crud api
authentication header, authorization header, basic auth, bearer header, http auth, credentials header
basic auth, basic authentication, http basic, username password auth, user pass, password authentication
digest auth, digest authentication, challenge response, nonce auth
password manager, password database, credential store, passwd, keyring, password mgr, credentials database
# --- software engineering / structure
test, unittest, spec, check, testcase, assertion, pytest, verify behaviour
mock, stub, fake, double, spy, patch, simulate, dummy
fixture, setup data, test data, sample data, seed, scaffold
benchmark, bench, measure speed, perf test, timing test, microbenchmark
lint, static analysis, check style, style check, linter, analyze code
refactor, restructure, clean up, rewrite, reorganize, simplify
deprecate, obsolete, legacy, phase out, outdated, old api
doc, docs, documentation, readme, manual, reference, guide
example, sample, demo, tutorial, illustration, snippet, quickstart
utility, util, helper, tool, utils, helpers, misc, toolbox, common
factory, builder, creator, constructor, maker, producer, generator
singleton, global instance, shared instance, one instance, global object
visitor, walker, traverser, tree walker, node visitor, ast visitor, transformer
observer, listener, subscriber, watcher, event listener, pubsub, publish subscribe
event, signal, notification, message, trigger, occurrence
handler, processor, worker, consumer, executor, responder, controller
manager, coordinator, supervisor, controller, orchestrator, registry
registry, catalog, directory, index, table of, lookup table, repository
context manager, with statement, enter exit, scope guard, raii, contextmanager, resource scope
generator, yield, lazy sequence, iterator function, producer, coroutine
property, getter, setter, accessor, mutator, attribute access, descriptor
descriptor, getattr, attribute hook, dynamic attribute, getattribute, magic attribute
metaclass, class factory, class creator, type factory, class decorator
reflection, introspection, inspect, dynamic lookup, getmembers, runtime inspection
import hook, module loader, importer, loader, finder, import machinery
namespace, scope, module scope, symbol table, globals, locals
alias, nickname, alternate name, synonym, shortcut, other name
abstract, virtual, pure virtual, unimplemented, base class, interface only
implement, realize, provide, satisfy, fulfil, concrete
override, redefine, specialize, replace method, shadow, supersede
legacy, compat, compatibility, backward compatible, old version, backport, shim
abstraction, layer, wrapper layer, indirection, encapsulation
pipeline, chain, stages, workflow, processing chain, flow, filter chain
middleware, interceptor, filter chain, wrapper handler, hook layer, decorator layer
policy, rule, strategy, constraint, guideline, regulation
rule, policy, constraint, condition, criterion, predicate
validate input, check input, sanity check, input validation, verify arguments
normalize, normalise, canonicalize, standardize, canonical form, clean up, sanitize input
canonical, standard form, normal form, normalized, reference form
default value, fallback, initial, preset, factory default
unique id, uuid, guid, identifier, unique identifier, serial number, ticket
counter, increment, sequence number, auto increment, serial, ticker
version control, vcs, git, scm, source control, repository, svn
diff, patch, delta, changeset, difference, changes, unified diff
changelog, release notes, history, change log, what's new, news
license, licence, copyright, terms, eula, legal
metadata, meta, info, descriptor, annotations, attributes
telemetry, metrics, statistics, stats, monitoring, instrumentation, analytics
statistics, stats, mean, average, median, mode, variance, stdev, stddev
average, mean, avg, arithmetic mean, midpoint, typical
round, rounding, truncate number, floor, ceil, ceiling, approximate
random number, rand, randint, random integer, uniform, sample, choice, pick
math, arithmetic, calculation, compute, calc, maths, numeric
calculate, compute, evaluate, work out, determine, figure out, derive
percent, percentage, ratio, proportion, fraction, rate, share
scale, resize, zoom, stretch, rescale, magnify, grow
rotate, spin, turn, cycle shift, circular shift, roll, rotation
point, coordinate, position, location, xy, vertex
color, colour, rgb, hue, shade, tint, palette
image, picture, bitmap, photo, graphic, png, jpeg, pixel
audio, sound, wave, music, voice, pcm
video, movie, clip, footage, stream video, frames
"""


def _parse() -> list[list[str]]:
    groups: list[list[str]] = []
    for line in _RAW.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        seen: list[str] = []
        for m in line.split(","):
            m = " ".join(m.strip().lower().split())
            if m and m not in seen:
                seen.append(m)
        if len(seen) >= 2:
            groups.append(seen)
    return groups


GROUPS: list[list[str]] = _parse()

MAX_EXPANSIONS_PER_WORD = 8


@lru_cache(maxsize=1)
def _index():
    """phrase index: first stem -> list of (stems tuple, group id, member text)."""
    from .rank import tokenize, STOPWORDS
    idx: dict[str, list[tuple[tuple[str, ...], int, str]]] = {}
    gstems: list[list[tuple[str, tuple[str, ...], tuple[str, ...]]]] = []
    for gi, g in enumerate(GROUPS):
        members = []
        for m in g:
            full = tuple(tokenize(m, keep_stopwords=True))
            content = tuple(tokenize(m))      # stopwords removed (what documents contain)
            if not full:
                continue
            members.append((m, full, content))
            if len(full) == 1 and not content:
                continue                       # a lone stopword is no trigger
            idx.setdefault(full[0], []).append((full, gi, m))
        gstems.append(members)
    return idx, gstems


def groups_for(word: str) -> list[int]:
    """Ids of the groups containing ``word`` (single word or phrase)."""
    from .rank import tokenize
    key = tuple(tokenize(word, keep_stopwords=True))
    idx, _ = _index()
    return sorted({gi for full, gi, _ in idx.get(key[0], []) if full == key} if key else set())


def related(word: str) -> list[str]:
    """Synonym surface forms of ``word`` (for inspection and tests)."""
    _, gstems = _index()
    out: list[str] = []
    for gi in groups_for(word):
        for m, _f, _c in gstems[gi]:
            if m not in out and m != word.lower():
                out.append(m)
    return out


def expand(words: Iterable[str], weight: float = 0.5,
           limit: int = MAX_EXPANSIONS_PER_WORD, keep=None) -> dict[str, tuple[float, str]]:
    """Expand query ``words`` (lowercase words in order, stopwords kept).

    Returns ``{stem: (weight, origin_phrase)}`` for synonym stems. ``origin_phrase``
    is the query text that triggered the group ("sign in"). Words of the query
    itself are never returned. ``keep(stem) -> bool`` (optional) vetoes triggers:
    a phrase expands only if ``keep`` accepts at least one of its stems (used to
    skip words so common in the repository that expanding them only adds noise)."""
    from .rank import tokenize, STOPWORDS  # noqa: F401
    ws = [w for w in (x.lower() for x in words) if w]
    full = [tokenize(w, keep_stopwords=True) for w in ws]
    flat: list[tuple[str, str]] = []           # (stem, surface)
    for w, t in zip(ws, full):
        if t:
            flat.append((t[0], w))
    stems = [s for s, _ in flat]
    own = {s for s in tokenize(" ".join(ws))}
    idx, gstems = _index()
    out: dict[str, tuple[float, str]] = {}
    n = len(stems)
    i = 0
    while i < n:
        cands = idx.get(stems[i], [])
        # longest phrase first
        best_len = 0
        hits: list[tuple[int, int, str]] = []
        for full_t, gi, m in cands:
            L = len(full_t)
            if tuple(stems[i:i + L]) == full_t:
                hits.append((L, gi, m))
        if hits:
            best_len = max(h[0] for h in hits)
            # longest phrases win, but a single-word hit still counts when it is the only kind
            used = [h for h in hits if h[0] == best_len]
            if keep is not None and not any(keep(x) for x in stems[i:i + best_len]):
                i += best_len
                continue
            origin = " ".join(s for _, s in flat[i:i + best_len])
            for L, gi, m in used:
                added = 0
                for m2, f2, c2 in gstems[gi]:
                    if f2 == tuple(stems[i:i + L]):
                        continue
                    if not c2:
                        continue
                    share = weight / len(c2) if len(c2) > 1 else weight
                    for t in c2:
                        if t in own:
                            continue
                        if t not in out or out[t][0] < share:
                            out[t] = (share, origin)
                    added += 1
                    if added >= limit:
                        break
        i += max(1, best_len)
    return out
