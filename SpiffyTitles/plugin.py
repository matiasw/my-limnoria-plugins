###
# Copyright (c) 2015, butterscotchstallion
# Copyright (c) 2020, oddluck <oddluck@riseup.net>
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#   * Redistributions of source code must retain the above copyright notice,
#     this list of conditions, and the following disclaimer.
#   * Redistributions in binary form must reproduce the above copyright notice,
#     this list of conditions, and the following disclaimer in the
#     documentation and/or other materials provided with the distribution.
#   * Neither the name of the author of this software nor the name of
#     contributors to this software may be used to endorse or promote products
#     derived from this software without specific prior written consent.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED.  IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.
###
from supybot.commands import *
import supybot.ircmsgs as ircmsgs
import supybot.ircutils as ircutils
import supybot.callbacks as callbacks
import supybot.utils as utils
import supybot.ircdb as ircdb
import supybot.log as log
import supybot.conf as conf
import re, sys, random, time, json, unicodedata, datetime
from urllib.parse import urlparse, parse_qsl, quote, unquote
from jinja2 import Template
import requests

try:
    from bs4 import BeautifulSoup, GuessedAtParserWarning
except ImportError as e:
    raise ImportError("%s. Try installing beautifulsoup4." % (e.args[0])) from None

# wikipedia-api is an optional dependency.  If unavailable we fall back
# to the default handler so the plugin still works without it.
try:
    import wikipediaapi
except ImportError:
    wikipediaapi = None

import warnings
warnings.filterwarnings("ignore", category=GuessedAtParserWarning, module=__name__)

try:
    from supybot.i18n import PluginInternationalization

    _ = PluginInternationalization("SpiffyTitles")
except ImportError:
    # Placeholder that allows to run the plugin on a bot
    # without the i18n module
    _ = lambda x: x


def _slug_title_coverage(url, title):
    """
    Compute the redundancy coverage ratio between a URL slug and a title.

    Returns a float in [0.0, 1.0] representing the fraction of meaningful
    slug tokens (length > 2) that appear in the normalised title token set.
    Returns None when the slug yields no meaningful tokens (e.g. bare
    domain, numeric-only path) so callers can distinguish "no signal" from
    "zero match".

    Normalisation pipeline (applied identically to slug and title):
    - NFKD Unicode decomposition, drop combining characters (strips all
      Latin-based diacritics: Romanian, French, Spanish, etc.)
    - Lowercase
    - Replace hyphens, en/em-dashes, and slashes with spaces
    - Strip every character that is not an ASCII letter, digit, or space
    - Split into a token set
    """
    # --- 1. Extract slug ------------------------------------------------
    path = urlparse(url).path
    segments = [s for s in path.split("/") if s]
    if not segments:
        return None
    slug = segments[-1]
    # Strip common file extensions
    slug = re.sub(r'\.[a-zA-Z0-9]{1,5}$', '', slug)
    # Strip trailing numeric ID (dash followed by 4+ digits at the end)
    slug = re.sub(r'-\d{4,}$', '', slug)

    # --- 2. Normalise pipeline ------------------------------------------
    def _normalise(text):
        nfkd = unicodedata.normalize("NFKD", text)
        ascii_only = "".join(
            c for c in nfkd if unicodedata.category(c) != "Mn"
        )
        lowered = ascii_only.lower()
        # Replace hyphens, en-dash (U+2013), em-dash (U+2014), and
        # forward/back slashes with spaces
        spaced = re.sub(r'[-\u2013\u2014/\\]', ' ', lowered)
        # Keep only ASCII letters, digits, and spaces
        cleaned = re.sub(r'[^a-z0-9 ]', '', spaced)
        return set(cleaned.split())

    slug_tokens = _normalise(slug)
    title_tokens = _normalise(title)

    # --- 3. Meaningful slug tokens (length > 2) -------------------------
    meaningful = {t for t in slug_tokens if len(t) > 2}
    if not meaningful:
        return None

    # --- 4. Coverage ----------------------------------------------------
    return len(meaningful & title_tokens) / len(meaningful)


def is_title_redundant(url, title, threshold=0.6):
    """
    Return True when the article title is redundant given the URL slug.

    Delegates coverage computation to _slug_title_coverage() and compares
    against threshold.  Returns False when threshold is 0 or when the slug
    yields no meaningful tokens.
    """
    if not threshold:
        return False
    coverage = _slug_title_coverage(url, title)
    if coverage is None:
        return False
    return coverage >= threshold


class SpiffyTitles(callbacks.Plugin):
    """Displays link titles when posted in a channel"""

    threaded = True
    callBefore = ["Web"]

    def __init__(self, irc):
        self.__parent = super(SpiffyTitles, self)
        self.__parent.__init__(irc)
        self.link_cache = {}
        self.handlers = {}
        self.timeout = self.registryValue("timeout")
        self.add_handlers()
        self.proxies = {}
        self.proxies["http"] = None
        self.proxies["https"] = None
        proxy = str(conf.supybot.protocols.http.proxy)
        if proxy:
            match = re.match(r"https?:\/\/", proxy, re.IGNORECASE)
            if not match:
                proxy = "http://{0}".format(proxy)
            self.proxies["http"] = proxy
            self.proxies["https"] = proxy

    def add_handlers(self):
        """
        Adds all handlers
        """
        self.add_youtube_handlers()
        self.add_imdb_handlers()
        self.add_imgur_handlers()
        self.add_coub_handlers()
        self.add_vimeo_handlers()
        self.add_dailymotion_handlers()
        self.add_wikipedia_handlers()
        self.add_reddit_handlers()
        self.add_hackernews_handlers()
        self.add_vredd_handlers()
        self.add_twitch_handlers()
        self.add_twitter_handlers()

    def add_twitter_handlers(self):
        self.handlers["twitter.com"] = self.handler_twitter
        self.handlers["www.twitter.com"] = self.handler_twitter
        self.handlers["x.com"] = self.handler_twitter
        self.handlers["www.x.com"] = self.handler_twitter

    def add_dailymotion_handlers(self):
        self.handlers["www.dailymotion.com"] = self.handler_dailymotion
        self.handlers["dailymotion.com"] = self.handler_dailymotion
        self.handlers["dai.ly"] = self.handler_dailymotion

    def add_vimeo_handlers(self):
        self.handlers["vimeo.com"] = self.handler_vimeo

    def add_coub_handlers(self):
        self.handlers["coub.com"] = self.handler_coub

    def add_wikipedia_handlers(self):
        self.handlers["wikipedia.org"] = self.handler_wikipedia

    def add_reddit_handlers(self):
        self.handlers["reddit.com"] = self.handler_reddit
        self.handlers["www.reddit.com"] = self.handler_reddit

    def add_hackernews_handlers(self):
        self.handlers["news.ycombinator.com"] = self.handler_hackernews
        self.handlers["ycombinator.com"] = self.handler_hackernews

    def add_vredd_handlers(self):
        self.handlers["v.redd.it"] = self.handler_vredd

    def add_twitch_handlers(self):
        """
        Enables meta info about Twitch links through the Twitch API
        """
        self.handlers["twitch.tv"] = self.handler_twitch
        self.handlers["www.twitch.tv"] = self.handler_twitch
        self.handlers["go.twitch.tv"] = self.handler_twitch
        self.handlers["clips.twitch.tv"] = self.handler_twitch

    def add_imdb_handlers(self):
        """
        Enables meta info about IMDB links through the OMDB API
        """
        self.handlers["imdb.com"] = self.handler_imdb

    def add_youtube_handlers(self):
        """
        Adds handlers for Youtube videos. The handler is matched based on the
        domain used in the URL.
        """
        self.handlers["youtube.com"] = self.handler_youtube
        self.handlers["youtu.be"] = self.handler_youtube

    def add_imgur_handlers(self):
        # Images mostly
        self.handlers["i.imgur.com"] = self.handler_imgur_image
        # Albums, galleries, etc
        self.handlers["imgur.com"] = self.handler_imgur

    def doPrivmsg(self, irc, msg):
        """
        Observe each channel message and look for links
        """
        channel = msg.channel
        message = msg.args[1]
        title = None
        log.debug("SpiffyTitles: doPrivmsg received message '%s' from %s in %s" % (message, msg.nick, channel))
        if not ircutils.isUserHostmask(msg.prefix):
            return
        if not irc.isChannel(channel):
            return
        if msg.nick.lower() == irc.nick.lower():
            return
        if callbacks.addressed(irc, msg) and self.registryValue(
            "ignoreAddressed", channel=channel, network=irc.network,
        ):
            return
        if ircdb.checkIgnored(msg.prefix, channel):
            return
        """
        Check if we require a capability to acknowledge this link
        """
        if self.registryValue("requireCapability", channel=channel, network=irc.network):
            if not self.user_has_capability(msg, irc.network):
                return
        """
        Configuration option determines whether we should
        ignore links that appear within an action
        """
        if self.registryValue("ignoreActionLinks", channel=channel, network=irc.network) and (
            ircmsgs.isCtcp(msg) or ircmsgs.isAction(msg)
        ):
            return
        if self.message_matches_ignore_pattern(message, channel, network=irc.network):
            log.debug(
                "SpiffyTitles: ignoring message due to ignoredMessagePattern match"
            )
            return
        if not self.is_channel_allowed(channel):
            log.debug(
                "SpiffyTitles: not responding to link in %s due to black/white "
                "list restrictions"
                % (channel)
            )
            return
        if self.registryValue("snarfMultipleUrls", channel=channel, network=irc.network):
            urls = self.get_urls_from_message(message, channel, irc.network)
        else:
            urls = self.get_urls_from_message(message, channel, irc.network)[0:1]
        log.debug("SpiffyTitles: extracted URLs %r" % (urls,))
        if not urls:
            return
        for url in urls:
            if url.strip():
                url = self.remove_control_characters(url)
                # Check if channel is allowed based on white/black list restrictions
                info = urlparse(url)
                domain = info.netloc
                is_ignored = self.is_ignored_domain(domain, channel, irc.network)
                if is_ignored:
                    log.debug(
                        "SpiffyTitles: URL ignored due to domain blacklist match: %s"
                        % url
                    )
                    return
                is_whitelisted_domain = self.is_whitelisted_domain(domain, channel, irc.network)
                whitelist_pattern = self.registryValue(
                    "whitelistDomainPattern", channel=channel, network=irc.network
                )
                if whitelist_pattern and not is_whitelisted_domain:
                    log.debug(
                        "SpiffyTitles: URL ignored due to domain whitelist mismatch: %s"
                        % url
                    )
                    return
                title = self.get_title_by_url(url, channel, irc.network, msg.nick)
                if title:
                    prefixed = self.registryValue("prefixNick", channel=channel, network=irc.network)
                    ignore_match = self.title_matches_ignore_pattern(title, channel, irc.network)
                    if ignore_match:
                        return
                    redundant_threshold = self.registryValue(
                        "redundantTitleThreshold",
                        channel=channel,
                        network=irc.network,
                    )
                    if redundant_threshold > 0.0:
                        coverage = _slug_title_coverage(url, title)
                        if coverage is None:
                            log.info(
                                "SpiffyTitles: redundancy check for %s"
                                " — coverage=n/a threshold=%.2f"
                                " — passed (no slug signal)"
                                % (url, redundant_threshold)
                            )
                        else:
                            redundant = is_title_redundant(
                                url, title, redundant_threshold
                            )
                            log.info(
                                "SpiffyTitles: redundancy check for %s"
                                " — coverage=%.2f %s threshold=%.2f — %s"
                                % (
                                    url,
                                    coverage,
                                    ">=" if redundant else "<",
                                    redundant_threshold,
                                    "suppressed" if redundant else "passed",
                                )
                            )
                            if redundant:
                                return
                    if not is_ignored:
                        irc.reply(title, prefixNick=prefixed)
                else:
                    if self.registryValue("default.enabled", channel, network=irc.network):
                        log.debug("SpiffyTitles: could not get a title for %s" % (url))
                    else:
                        log.debug(
                            "SpiffyTitles: could not get a title for %s but default    "
                            "                                handler is disabled"
                            % (url)
                        )

    def handler_default(self, url, channel, network):
        """
        Default handler for websites
        """
        if self.registryValue("default.enabled", channel=channel, network=network):
            log.debug("SpiffyTitles: calling default handler for %s" % (url))
            default_template = Template(
                self.registryValue("default.template", channel=channel, network=network)
            )
            (title, is_redirect) = self.get_source_by_url(url, channel, network)
            if title:
                title_template = default_template.render(
                    title=title, redirect=is_redirect
                )
                return title_template
            else:
                return
        else:
            log.debug(
                "SpiffyTitles: default handler fired but doing nothing because disabled"
            )

    def get_title_by_url(self, url, channel, network, origin_nick=None):
        """
        Retrieves the title of a website based on the URL provided
        """
        info = urlparse(url)
        if not info.netloc and not info.scheme:
            info = urlparse("http://" + url)
        domain = info.netloc
        title = None
        """
        Check if we have this link cached according to the cache lifetime. If so, serve
        link from the cache instead of calling handlers.
        """
        if self.registryValue("cacheGlobal"):
            channel = "global"
        cached_link = self.get_link_from_cache(url, channel, network)
        if cached_link:
            title = cached_link["title"]
        else:
            log.debug("SpiffyTitles: looking up handler for domain %s" % (domain,))
        if domain in self.handlers:
                log.debug("SpiffyTitles: found handler for domain %s" % (domain,))
                handler = self.handlers[domain]
                title = handler(url, info, channel, network)
        else:
                log.debug("SpiffyTitles: no direct handler for domain %s, trying base domain" % (domain,))
                base_domain = self.get_base_domain("http://" + domain)
                log.debug("SpiffyTitles: base domain is %s" % (base_domain,))
                if base_domain in self.handlers:
                    log.debug("SpiffyTitles: found handler for base domain %s" % (base_domain,))
                    handler = self.handlers[base_domain]
                    title = handler(url, info, channel, network)
                else:
                    log.debug("SpiffyTitles: no handler found for base domain %s" % (base_domain,))
                    if self.registryValue("default.enabled", channel=channel, network=network):
                        title = self.handler_default(url, channel, network)
        if title and not cached_link:
            title = self.get_formatted_title(title, channel, network)
            # Update link cache
            log.debug("SpiffyTitles: caching %s" % (url))
            now = datetime.datetime.now()
            if (channel, network) not in self.link_cache:
                self.link_cache[channel, network] = []
            self.link_cache[channel, network].append(
                {
                    "url": url,
                    "timestamp": now,
                    "title": title,
                    "from": origin_nick,
                    "channel": channel,
                    "network": network,
                }
            )
        elif title and cached_link:
            self.link_cache[channel, network].append(cached_link)
            log.debug("SpiffyTitles: serving link from cache: %s" % (url))
        # If we still don't have a title (default handler disabled or handler
        # returned nothing), attempt to fetch the page and scrape the <title>.
        if not title and not cached_link:
            log.debug("SpiffyTitles: no handler/title; falling back to HTML scrape")
            (plain, _) = self.get_source_by_url(url, channel, network)
            return plain
        return title

    def get_link_from_cache(self, url, channel, network):
        """
        Looks for a URL in the link cache and returns info about if it's not stale
        according to the configured cache lifetime, or None. If cacheLifetime is 0,
        then cache is disabled and we can immediately return
        """
        cache_lifetime_in_seconds = int(self.registryValue("cacheLifetime"))
        if cache_lifetime_in_seconds == 0:
            return
        # No cache yet
        if len(self.link_cache) == 0:
            return
        cached_link = None
        now = datetime.datetime.now()
        stale = False
        seconds = 0
        if (channel, network) in self.link_cache:
            for i in range(len(self.link_cache[channel, network])):
                if self.link_cache[channel, network][i]["url"] == url:
                    cached_link = self.link_cache[channel, network].pop(i)
                    break
        # Found link, check timestamp
        if cached_link:
            seconds = (now - cached_link["timestamp"]).total_seconds()
            if seconds >= cache_lifetime_in_seconds:
                stale = True
        if stale:
            log.debug("SpiffyTitles: %s was sent %s seconds ago" % (url, seconds))
        else:
            return cached_link

    def is_channel_allowed(self, channel):
        """
        Checks channel whitelist and blacklist to determine if the current
        channel is allowed to display titles.
        """
        channel = channel.lower()
        is_allowed = False
        white_list = self.filter_empty(self.registryValue("channelWhitelist"))
        black_list = self.filter_empty(self.registryValue("channelBlacklist"))
        white_list_empty = len(white_list) == 0
        black_list_empty = len(black_list) == 0
        # Most basic case: both white and blacklist are empty. Any channel is allowed.
        if white_list_empty and black_list_empty:
            is_allowed = True
        # If there is a white list, blacklist is ignored.
        if white_list:
            is_allowed = channel in white_list
        # Finally, check blacklist
        if not white_list and black_list:
            is_allowed = channel not in black_list
        return is_allowed

    def filter_empty(self, input):
        """
        Remove all empty strings from a list
        """
        return set([channel for channel in input if len(channel.strip())])

    def is_ignored_domain(self, domain, channel, network):
        """
        Checks domain against a regular expression
        """
        pattern = self.registryValue("ignoredDomainPattern", channel=channel, network=network)
        if pattern:
            log.debug("SpiffyTitles: matching %s against %s" % (domain, str(pattern)))
            try:
                pattern_search_result = re.search(pattern, domain)
                if pattern_search_result:
                    match = pattern_search_result.group()
                    return match
            except re.error:
                log.error("SpiffyTitles: invalid regular expression: %s" % (pattern))

    def is_whitelisted_domain(self, domain, channel, network):
        """
        Checks domain against a regular expression
        """
        pattern = self.registryValue("whitelistDomainPattern", channel=channel, network=network)
        if pattern:
            log.debug("SpiffyTitles: matching %s against %s" % (domain, str(pattern)))
            try:
                pattern_search_result = re.search(pattern, domain)
                if pattern_search_result:
                    match = pattern_search_result.group()
                    return match
            except re.error:
                log.error("SpiffyTitles: invalid regular expression: %s" % (pattern))

    def get_formatted_title(self, title, channel, network):
        """
        Remove cruft from title and apply bold if applicable
        """
        use_bold = self.registryValue("useBold", channel=channel, network=network)
        # Replace anywhere in string
        title = re.sub(r"\s+", " ", title)
        if use_bold:
            title = ircutils.bold(title).strip()
        return title

    def get_title_from_html(self, html, channel, network):
        """
        Retrieves value of <title> tag from HTML
        """
        title = None
        soup = BeautifulSoup(html)
        if soup:
            try:
                title = soup.title.string.strip()
            except:
                title = self.registryValue("badLinkText", channel=channel, network=network)
        return title

    def get_source_by_url(self, url, channel, network, retries=1):
        """
        Get the HTML of a website based on a URL
        """
        max_retries = self.registryValue("maxRetries")
        if retries >= max_retries:
            log.debug("SpiffyTitles: hit maximum retries for %s" % url)
            return (None, False)
        log.debug("SpiffyTitles: attempt #%s for %s" % (retries, url))
        is_redirect = False
        try:
            headers = self.get_headers(channel, network)
            log.debug("SpiffyTitles: requesting %s" % (url))
            with requests.get(
                url,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=True,
                stream=True,
                proxies=self.proxies,
            ) as request:
                request.raise_for_status()
                if request.history:
                    # check the top two domain levels
                    link_domain = self.get_base_domain(request.history[0].url)
                    real_domain = self.get_base_domain(request.url)
                    if link_domain != real_domain:
                        is_redirect = True
                        for redir in request.history:
                            log.debug(
                                "SpiffyTitles: Redirect %s from %s"
                                % (redir.status_code, redir.url)
                            )
                        log.debug("SpiffyTitles: Final url %s" % (request.url))
                        info = urlparse(request.url)
                        domain = info.netloc
                        is_ignored = self.is_ignored_domain(domain, channel, network)
                        if is_ignored:
                            log.debug(
                                "SpiffyTitles: URL ignored due to domain blacklist"
                                " match: %s"
                                % url
                            )
                            return
                        whitelist_pattern = self.registryValue(
                            "whitelistDomainPattern", channel=channel, network=network
                        )
                        is_whitelisted_domain = self.is_whitelisted_domain(
                            domain, channel, network
                        )
                        if whitelist_pattern and not is_whitelisted_domain:
                            log.debug(
                                "SpiffyTitles: URL ignored due to domain whitelist"
                                " mismatch: %s"
                                % url
                            )
                            return
                        text = self.get_title_by_url(request.url, channel, network)
                        text = text.lstrip("\x02").lstrip("^").strip()
                        return (text, is_redirect)
                # Check the content type
                content_type = request.headers.get("content-type", "").split(";")[0].strip()
                acceptable_types = self.registryValue("default.mimeTypes")
                log.debug("SpiffyTitles: content type %s" % (content_type))
                if content_type in acceptable_types:
                    text = request.content
                    if text:
                        return (self.get_title_from_html(text, channel, network), is_redirect)
                    else:
                        log.debug("SpiffyTitles: empty content from %s" % (url))
                else:
                    log.debug(
                        "SpiffyTitles: unacceptable mime type %s for url %s"
                        % (content_type, url)
                    )
                    size = request.headers.get("content-length")
                    if size:
                        size = self.get_readable_file_size(int(size))
                    file_template = self.registryValue(
                        "default.fileTemplate", channel=channel, network=network
                    )
                    text = Template(file_template).render(
                        {"type": content_type, "size": size}
                    )
                    return (text, is_redirect)
        except requests.exceptions.MissingSchema as e:
            url_wschema = "http://%s" % (url)
            log.error("SpiffyTitles missing schema. Retrying with %s" % (url_wschema))
            info = urlparse(url_wschema)
            if self.is_ignored_domain(info.netloc, channel, network):
                return
            else:
                return self.get_source_by_url(url_wschema, channel, network)
        except requests.exceptions.Timeout as e:
            log.error("SpiffyTitles Timeout: %s" % (str(e)))
            return self.get_source_by_url(url, channel, network, retries + 1)
        except requests.exceptions.ConnectionError as e:
            log.error("SpiffyTitles ConnectionError: %s" % (str(e)))
            return self.get_source_by_url(url, channel, network, retries + 1)
        except requests.exceptions.HTTPError as e:
            log.error("SpiffyTitles HTTPError: %s" % (str(e)))
            text = self.registryValue("badLinkText", channel=channel, network=network)
            return (text, is_redirect)
        except requests.exceptions.InvalidURL as e:
            log.error("SpiffyTitles InvalidURL: %s" % (str(e)))
            text = self.registryValue("badLinkText", channel=channel, network=network)
            return (text, is_redirect)
        return (None, False)

    def get_base_domain(self, url):
        """
        Returns the FQDN comprising the top two domain levels
        """
        return ".".join(urlparse(url).netloc.rsplit(".", 2)[-2:])

    def get_headers(self, channel, network):
        agent = self.get_user_agent()
        language = self.registryValue("default.language", channel, network)
        headers = {
            "User-Agent": agent,
            "Accept-Language": "{0}".format(language),
        }
        return headers

    def get_user_agent(self):
        """
        Returns a random user agent from the ones available
        """
        agents = self.registryValue("default.userAgents")
        return random.choice(agents)

    def message_matches_ignore_pattern(self, input, channel, network=None):
        """
        Checks message against ignoredMessagePattern to determine
        whether the message should be ignored.
        """
        match = False
        pattern = self.registryValue("ignoredMessagePattern")
        if pattern:
            match = re.search(pattern, input)
        return match

    def title_matches_ignore_pattern(self, input, channel, network):
        """
        Checks message against ignoredTitlePattern to determine
        whether the title should be ignored.
        """
        match = False
        pattern = self.registryValue("ignoredTitlePattern", channel=channel, network=network)
        if pattern:
            match = re.search(pattern, input)
            if match:
                log.debug(
                    "SpiffyTitles: title %s matches ignoredTitlePattern for %s"
                    % (input, channel)
                )
        return match

    def get_urls_from_message(self, input, channel, network):
        """
        Find the first string that looks like a URL from the message
        """
        url_re = self.registryValue("urlRegexp", channel, network)
        if not url_re:
            url_re = utils.web._httpUrlRe
        matches = re.findall(url_re, input)
        return matches

    def remove_control_characters(self, s):
        return "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")

    def user_has_capability(self, msg, network):
        mask = msg.prefix
        required_capability = self.registryValue("requireCapability", channel=msg.channel, network=network)
        cap = ircdb.makeChannelCapability(msg.channel, required_capability)
        has_cap = ircdb.checkCapability(mask, cap, ignoreDefaultAllow=True)
        if has_cap:
            log.debug(
                "SpiffyTitles: %s has required capability '%s'"
                % (mask, required_capability)
            )
        else:
            log.debug(
                "SpiffyTitles: %s does NOT have required capability '%s'"
                % (mask, required_capability)
            )
        return has_cap

    def get_readable_file_size(self, num, suffix="B"):
        """
        Returns human readable file size
        """
        for unit in ["", "Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi"]:
            if abs(num) < 1024.0:
                return "%3.1f%s%s" % (num, unit, suffix)
            num /= 1024.0
        return "%.1f%s%s" % (num, "Yi", suffix)

    def get_image_file_size(self, image_url):
        """
        Get the file size of an image by making a HEAD request
        """
        try:
            log.debug("SpiffyTitles: getting file size for %s" % image_url)
            response = requests.head(image_url, timeout=self.timeout, proxies=self.proxies)
            response.raise_for_status()
            content_length = response.headers.get('Content-Length')
            if content_length:
                return int(content_length)
        except (requests.exceptions.RequestException, ValueError) as e:
            log.debug("SpiffyTitles: failed to get file size for %s: %s" % (image_url, e))
        return None

    def get_template(self, handler_template, channel, network):
        """
        Returns the requested template object.
        """
        template = Template(self.registryValue(handler_template, channel=channel, network=network))
        return template

    def handler_dailymotion(self, url, info, channel, network):
        """
        Handles dailymotion links
        """
        dailymotion_handler_enabled = self.registryValue(
            "dailymotion.enabled", channel=channel, network=network
        )
        if not dailymotion_handler_enabled:
            return self.handler_default(url, channel, network)
        log.debug("SpiffyTitles: calling dailymotion handler for %s" % url)
        title = None
        video_id = None
        """ Get video ID """
        if "/video/" in info.path:
            video_id = info.path.lstrip("/video/").split("_")[0]
        elif "dai.ly" in url:
            video_id = url.split("/")[-1].split("?")[0]
        if not video_id:
            log.error(
                "SpiffyTitles: unable to get dailymotion video_id for URL: %s" % url
            )
            return self.handler_default(url, channel, network)
        fields = "id,title,owner.screenname,duration,views_total"
        api_url = "https://api.dailymotion.com/video/%s?fields=%s" % (video_id, fields,)
        log.debug("SpiffyTitles: looking up dailymotion info: %s", api_url)
        try:
            request = requests.get(api_url, timeout=self.timeout, proxies=self.proxies)
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: dailymotion error: {0}".format(e))
            return self.handler_default(url, channel, network)
        response = json.loads(request.content.decode())
        if response and "title" in response:
            video = response
            dailymotion_template = Template(
                self.registryValue("dailymotion.template", channel=channel, network=network)
            )
            video["views_total"] = "{:,}".format(int(video["views_total"]))
            video["duration"] = self.get_duration_from_seconds(video["duration"])
            video["ownerscreenname"] = video["owner.screenname"]
            title = dailymotion_template.render(video)
        else:
            log.debug(
                "SpiffyTitles: received unexpected payload from video: %s" % api_url
            )
        if not title:
            log.debug("SpiffyTitles: could not get dailymotion info for %s" % url)
            return self.handler_default(url, channel, network)
        else:
            return title

    def handler_vimeo(self, url, domain, channel, network):
        """
        Handles Vimeo links
        """
        vimeo_handler_enabled = self.registryValue("vimeo.enabled", channel=channel, network=network)
        if not vimeo_handler_enabled:
            return self.handler_default(url, channel, network)
        log.debug("SpiffyTitles: calling vimeo handler for %s" % url)
        title = None
        video_id = None
        """ Get video ID """
        result = re.search(r"/(?:manage/videos/)?(\d+)/?$", domain.path)
        if result:
            video_id = result.group(1)
        if not video_id:
            log.error("SpiffyTitles: Failed to get Vimeo video ID from URL: %s" % url)
            return self.handler_default(url, channel, network)
        api_url = "https://vimeo.com/api/v2/video/%s.json" % video_id
        log.debug("SpiffyTitles: looking up vimeo info: %s", api_url)
        try:
            request = requests.get(api_url, timeout=self.timeout, proxies=self.proxies)
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: vimeo error: {0}".format(e))
            return self.handler_default(url, channel, network)
        response = json.loads(request.content.decode())
        if response and "title" in response[0]:
            video = response[0]
            vimeo_template = Template(
                self.registryValue("vimeo.template", channel=channel, network=network)
            )
            """
            Some videos do not have this information available
            """
            if "stats_number_of_plays" in video:
                int_plays = int(video["stats_number_of_plays"])
                video["stats_number_of_plays"] = "{:,}".format(int_plays)
            else:
                video["stats_number_of_plays"] = 0
            if "stats_number_of_comments" in video:
                int_comments = int(video["stats_number_of_comments"])
                video["stats_number_of_comments"] = "{:,}".format(int_comments)
            else:
                video["stats_number_of_comments"] = 0
            video["duration"] = self.get_duration_from_seconds(video["duration"])
            title = vimeo_template.render(video)
        else:
            log.debug(
                "SpiffyTitles: received unexpected payload from video: %s" % api_url
            )
        if not title:
            log.debug("SpiffyTitles: could not get vimeo info for %s" % url)
            return self.handler_default(url, channel, network)
        else:
            return title

    def handler_coub(self, url, domain, channel, network):
        """
        Handles coub.com links
        """
        coub_handler_enabled = self.registryValue("coub.enabled", channel=channel, network=network)
        if not coub_handler_enabled:
            return self.handler_default(url, channel, network)
        log.debug("SpiffyTitles: calling coub handler for %s" % url)
        title = None
        video_id = None
        """ Get video ID """
        if "/view/" in url:
            video_id = url.split("/view/")[1]
            """ Remove any query strings """
            if "?" in video_id:
                video_id = video_id.split("?")[0]
                log.debug("SpiffyTitles: extracted coub video ID %s from URL %s" % (video_id, url))
        if not video_id:
            log.error("SpiffyTitles: Failed to get Coub video ID for URL: %s" % url)
            return self.handler_default(url, channel, network)
        api_url = "https://coub.com/api/v2/coubs/%s" % video_id
        headers = {"User-Agent": self.get_user_agent()}
        try:
            request = requests.get(
                api_url,
                timeout=self.timeout,
                proxies=self.proxies,
                headers=headers,
            )
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: coub error: {0}".format(e))
            return self.handler_default(url, channel, network)
        response = json.loads(request.content.decode())
        if response:
            video = response
            coub_template = Template(self.registryValue("coub.template"))
            video["likes_count"] = "{:,}".format(int(video["likes_count"]))
            video["recoubs_count"] = "{:,}".format(int(video["recoubs_count"]))
            video["views_count"] = "{:,}".format(int(video["views_count"]))
            title = coub_template.render(video)
        if not title:
            log.debug("SpiffyTitles: Coub handler failed to get data for URL: %s" % url)
            return self.handler_default(url, channel, network)
        else:
            return title

    def get_video_id_from_url(self, url, info):
        """
        Get YouTube video ID from URL
        """
        try:
            path = info.path
            domain = info.netloc
            video_id = ""
            if domain == "youtu.be" or "/shorts/" in path or "/live/" in path:
                video_id = path.split("/")[-1]
            else:
                parsed = parse_qsl(info.query)
                params = dict(parsed)
                if "v" in params:
                    video_id = params["v"]
            if video_id:
                return video_id
            else:
                log.debug("SpiffyTitles: error getting video id from %s" % (url))
        except IndexError as e:
            log.error(
                "SpiffyTitles: error getting video id from %s (%s)" % (url, str(e))
            )

    def get_playlist_id_from_url(self, url, info):
        """
        Extract a playlist ID from a YouTube URL by looking for the
        "list" query parameter.  Returns the ID or None if not present.
        """
        try:
            parsed = parse_qsl(info.query)
            params = dict(parsed)
            if "list" in params:
                return params["list"]
        except Exception as e:
            log.error(
                "SpiffyTitles: error getting playlist id from %s (%s)" % (url, str(e))
            )
        return None

    def get_channel_id_from_url(self, url, info, api_key):
        """
        Get YouTube channel ID from URL
        """
        try:
            parsed_url = info
            if not parsed_url.netloc:
                parsed_url = urlparse("http://" + url)

            if 'youtube.com' in parsed_url.netloc:
                path_parts = parsed_url.path.rstrip('/').split('/')
                if len(path_parts) > 2 and path_parts[-1] == 'live':
                    path_parts.pop()
                channel_path = '/'.join(path_parts)
                # URL of the form https://www.youtube.com/user/username:
                if 'user' in path_parts:
                    username = path_parts[path_parts.index('user') + 1]
                    api_url = 'https://www.googleapis.com/youtube/v3/channels'
                    log.debug("SpiffyTitles: requesting %s for channel type 1" % (api_url))
                    try:
                        request = requests.get(
                            api_url, timeout=self.timeout, proxies=self.proxies,
                            params={
                                'part': 'id',
                                'forUsername': username,
                                'key': api_key
                            }
                        )
                        request.raise_for_status()
                        data = json.loads(request.content.decode())
                        if data['items']:
                            return data['items'][0]['id']
                    except (
                        requests.exceptions.RequestException,
                        requests.exceptions.HTTPError,
                    ) as e:
                        log.error("SpiffyTitles: YouTube Error: {0}".format(e))
                # URL of the form https://www.youtube.com/channel/UC_x5XG1OV2P6uZZ5FSM9Ttw:
                elif 'channel' in path_parts:
                    return path_parts[path_parts.index('channel') + 1]
                # handle https://www.youtube.com/@GoogleDevelopers style URLs:
                elif "@" in channel_path:
                    handle = channel_path.split("@", 1)[1]
                    # Step 1: search for the channel by handle or name
                    search_url = "https://www.googleapis.com/youtube/v3/search"
                    log.debug("SpiffyTitles: searching for channel handle %s" % handle)
                    try:
                        search_request = requests.get(
                            search_url,
                            timeout=self.timeout,
                            proxies=self.proxies,
                            params={
                                "part": "snippet",
                                "type": "channel",
                                "q": handle,
                                "key": api_key,
                            },
                        )
                        search_request.raise_for_status()
                        search_data = search_request.json()
                        if search_data.get("items"):
                            channel_id = search_data["items"][0]["id"]["channelId"]
                            # Step 2: return the channel ID directly
                            return channel_id
                    except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
                        log.error("SpiffyTitles: YouTube Error: {0}".format(e))
                # handle https://www.youtube.com/<channelname> style URLs (no @, user, or channel)
                elif len(path_parts) == 2 and path_parts[1] and not path_parts[1].startswith(("@", "user", "channel")):
                    channel_name = path_parts[1]
                    api_url = "https://www.googleapis.com/youtube/v3/channels"
                    for parameter, identifier in (
                        ("forUsername", channel_name),
                        ("forHandle", "@" + channel_name),
                    ):
                        try:
                            request = requests.get(
                                api_url,
                                timeout=self.timeout,
                                proxies=self.proxies,
                                params={
                                    "part": "id",
                                    parameter: identifier,
                                    "key": api_key,
                                },
                            )
                            request.raise_for_status()
                            data = request.json()
                            if data.get("items"):
                                return data["items"][0]["id"]
                        except (
                            requests.exceptions.RequestException,
                            requests.exceptions.HTTPError,
                        ) as e:
                            log.error("SpiffyTitles: YouTube Error: {0}".format(e))

                    search_url = "https://www.googleapis.com/youtube/v3/search"
                    log.debug(f"SpiffyTitles: searching for channel name {channel_name}")
                    try:
                        search_request = requests.get(
                            search_url,
                            timeout=self.timeout,
                            proxies=self.proxies,
                            params={
                                "part": "snippet",
                                "type": "channel",
                                "q": channel_name,
                                "key": api_key,
                            },
                        )
                        search_request.raise_for_status()
                        search_data = search_request.json()
                        if search_data.get("items"):
                            channel_id = search_data["items"][0]["id"]["channelId"]
                            return channel_id
                    except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
                        log.error(f"SpiffyTitles: YouTube Error: {e}")
                return None

        except Exception as e:
            log.debug(
                "SpiffyTitles: error getting channel id from %s (%s)" % (url, str(e))
            )
 
    def handler_youtube(self, url, info, channel, network):
        """
        Uses the Youtube API to provide additional meta data about
        Youtube links posted.  Supports video, channel and playlist URLs.
        """
        type = "video"
        youtube_handler_enabled = self.registryValue("youtube.enabled", channel, network)
        if not youtube_handler_enabled:
            return self.handler_default(url, channel, network)
        query = dict(parse_qsl(info.query)).get("search_query")
        if info.path == "/results" and query:
            log.debug("SpiffyTitles: handling YouTube search results for query %r" % query)
            default_template = Template(
                self.registryValue("default.template", channel=channel, network=network)
            )
            return default_template.render(title="%s - YouTube" % query, redirect=False)

        developer_key = self.registryValue("youtube.developerKey")
        if not developer_key:
            log.info(
                "SpiffyTitles: no Youtube developer key set! Check the documentation "
                "for instructions."
            )
            return None

        # Normalize /@<handle>/shorts URLs to /@<handle> for channel handler

        # Accept both /shorts and /shorts/ endings
        if (
            info.netloc.endswith("youtube.com")
            and info.path.startswith("/@")
            and (info.path.endswith("/shorts") or info.path.endswith("/shorts/"))
        ):
            # Remove /shorts or /shorts/ from the end
            if info.path.endswith("/shorts/"):
                new_path = info.path[: -len("/shorts/")]
            else:
                new_path = info.path[: -len("/shorts")]
            if not new_path.endswith("/"):
                new_path += "/"
            new_url = url.replace(info.path, new_path.rstrip("/"))
            log.debug(f"SpiffyTitles: normalized YouTube shorts channel URL to: {new_url}")
            from urllib.parse import urlparse
            info = urlparse(new_url)
            url = new_url

        log.debug("SpiffyTitles: calling Youtube handler for %s" % (url))

        # determine ids from URL
        video_id = self.get_video_id_from_url(url, info)
        playlist_id = self.get_playlist_id_from_url(url, info)
        if playlist_id and not video_id:
            type = "playlist"
        elif not video_id:
            log.debug(
                "SpiffyTitles: Failed to get YouTube video ID for URL: {0}, trying channel ID...".format(url)
            )
            channel_id = self.get_channel_id_from_url(url, info, developer_key)
            if not channel_id:
                log.debug(
                    "SpiffyTitles: Failed to get Youtube Channel ID for URL: {0}".format(url)
                )
                return self.handler_default(url, channel, network)
            else:
                type = "channel"
        else:
            type = "video"
        yt_template = Template(self.registryValue("youtube.template", channel))
        title = ""
        if type == "video":
            options = {
                "part": "snippet,statistics,contentDetails",
                "maxResults": 1,
                "key": developer_key,
                "id": video_id,
            }
            api_url = "https://www.googleapis.com/youtube/v3/videos"
            log.debug("SpiffyTitles: requesting %s" % (api_url))
            try:
                request = requests.get(
                    api_url, params=options, timeout=self.timeout, proxies=self.proxies
                )
                request.raise_for_status()
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: YouTube Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            response = json.loads(request.content.decode())
            if not response or not response.get("items"):
                log.error("SpiffyTitles: Failed to parse YouTube JSON response")
                return self.handler_default(url, channel, network)
            try:
                items = response["items"]
                video = items[0]
                snippet = video["snippet"]
                title = snippet["title"]
                statistics = video["statistics"]
                view_count = 0
                like_count = 0
                dislike_count = 0
                comment_count = 0
                favorite_count = 0
                restricted = False
                if "viewCount" in statistics:
                    view_count = "{:,}".format(int(statistics["viewCount"]))
                if "likeCount" in statistics:
                    like_count = "{:,}".format(int(statistics["likeCount"]))
                if "dislikeCount" in statistics:
                    dislike_count = "{:,}".format(int(statistics["dislikeCount"]))
                if "favoriteCount" in statistics:
                    favorite_count = "{:,}".format(int(statistics["favoriteCount"]))
                if "commentCount" in statistics:
                    comment_count = "{:,}".format(int(statistics["commentCount"]))
                channel_title = snippet["channelTitle"]
                video_duration = video["contentDetails"]["duration"]
                duration_seconds = self.get_total_seconds_from_duration(video_duration)
                """
                #23 - If duration is zero, then it"s a LIVE video
                """
                if duration_seconds > 0:
                    duration = self.get_duration_from_seconds(duration_seconds)
                else:
                    duration = "LIVE"
                if "ytRating" in video["contentDetails"]["contentRating"]:
                    restricted = True
                published = snippet["publishedAt"].split("T")[0]
                timestamp = self.get_timestamp_from_youtube_url(url)
                yt_logo = self.get_youtube_logo(channel, network)
                compiled_template = yt_template.render(
                    {
                        "title": title,
                        "duration": duration,
                        "timestamp": timestamp,
                        "view_count": view_count,
                        "like_count": like_count,
                        "dislike_count": dislike_count,
                        "comment_count": comment_count,
                        "favorite_count": favorite_count,
                        "channel_title": channel_title,
                        "published": published,
                        "restricted": restricted,
                        "yt_logo": yt_logo,
                    }
                )
                title = compiled_template
            except IndexError as e:
                log.error(
                    "SpiffyTitles: IndexError. Youtube API JSON response: %s" % (str(e))
                )
        elif type == "channel":
            options = {
                "part": "snippet,statistics,contentDetails",
                "maxResults": 1,
                "key": developer_key,
                "id": channel_id,
            }
            api_url = "https://www.googleapis.com/youtube/v3/channels"
            log.debug("SpiffyTitles: requesting %s" % (api_url))
            try:
                request = requests.get(
                    api_url, params=options, timeout=self.timeout, proxies=self.proxies
                )
                request.raise_for_status()
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: YouTube Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            response = json.loads(request.content.decode())
            if not response or not response.get("items"):
                log.error("SpiffyTitles: Failed to parse YouTube JSON response")
                return self.handler_default(url, channel, network)
            try:
                items = response["items"]
                yt_channel = items[0]
                snippet = yt_channel["snippet"]
                title = snippet["title"]
                statistics = yt_channel["statistics"]
                view_count = 0
                subscriber_count = 0
                video_count = 0
                if "viewCount" in statistics:
                    view_count = "{:,}".format(int(statistics["viewCount"]))
                if "subscriberCount" in statistics:
                    subscriber_count = "{:,}".format(int(statistics["subscriberCount"]))
                if "videoCount" in statistics:
                    video_count = "{:,}".format(int(statistics["videoCount"]))
                yt_logo = self.get_youtube_logo(channel, network)
                title = yt_logo + " :: " + "Channel: " + title + " :: Views: " + view_count + " :: Subscribers: " + subscriber_count + " :: Videos: " + video_count
            except IndexError as e:
                log.error(
                    "SpiffyTitles: IndexError. Youtube API JSON response: %s" % (str(e))
                )
        elif type == "playlist":
            options = {
                "part": "snippet,contentDetails",
                "maxResults": 1,
                "key": developer_key,
                "id": playlist_id,
            }
            api_url = "https://www.googleapis.com/youtube/v3/playlists"
            log.debug("SpiffyTitles: requesting %s" % (api_url))
            try:
                request = requests.get(
                    api_url, params=options, timeout=self.timeout, proxies=self.proxies
                )
                request.raise_for_status()
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: YouTube Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            response = json.loads(request.content.decode())
            if not response or not response.get("items"):
                log.error("SpiffyTitles: Failed to parse YouTube JSON response")
                return self.handler_default(url, channel, network)
            try:
                items = response["items"]
                playlist = items[0]
                snippet = playlist["snippet"]
                title = snippet.get("title", "")
                item_count = playlist.get("contentDetails", {}).get("itemCount", 0)
                channel_title = snippet.get("channelTitle", "")
                published = snippet.get("publishedAt", "").split("T")[0]
                yt_logo = self.get_youtube_logo(channel, network)
                # build a simple output string; no statistics available on
                # playlist resources so we just show the number of videos.
                title = yt_logo + " :: " + "Playlist: " + title + " :: Published at: " + published + " :: Videos: " + str(item_count)
                if channel_title:
                    title += " :: Channel: " + channel_title
            except IndexError as e:
                log.error(
                    "SpiffyTitles: IndexError. Youtube API JSON response: %s" % (str(e))
                )
        # If we found a title, return that. otherwise, use default handler
        if title:
            return title
        else:
            log.debug("SpiffyTitles: falling back to default handler")
            return self.handler_default(url, channel, network)

    def get_duration_from_seconds(self, duration_seconds):
        m, s = divmod(duration_seconds, 60)
        h, m = divmod(m, 60)
        duration = "%02d:%02d" % (m, s)
        """ Only include hour if the video is at least 1 hour long """
        if h > 0:
            duration = "%02d:%s" % (h, duration)
        return duration

    def get_youtube_logo(self, channel, network):
        use_bold = self.registryValue("useBold", channel, network)
        if use_bold:
            yt_logo = "{0}\x0F\x02".format(self.registryValue("youtube.logo", channel, network))
        else:
            yt_logo = "{0}\x0F".format(self.registryValue("youtube.logo", channel, network))
        return yt_logo

    def get_total_seconds_from_duration(self, input):
        """
        Duration comes in a format like this: PT4M41S which translates to
        4 minutes and 41 seconds. This method returns the total seconds
        so that the duration can be parsed as usual.
        """
        regex = re.compile(
            r"""
                   (?P<sign>    -?) P
                (?:(?P<years>  \d+) Y)?
                (?:(?P<months> \d+) M)?
                (?:(?P<days>   \d+) D)?
            (?:                     T
                (?:(?P<hours>  \d+) H)?
                (?:(?P<minutes>\d+) M)?
                (?:(?P<seconds>\d+) S)?
            )?
            """,
            re.VERBOSE,
        )
        duration = regex.match(input).groupdict(0)
        delta = datetime.timedelta(
            hours=int(duration["hours"]),
            minutes=int(duration["minutes"]),
            seconds=int(duration["seconds"]),
        )
        return delta.total_seconds()

    def get_timestamp_from_youtube_url(self, url):
        """
        Get YouTube timestamp
        """
        pattern = r"[?&]t=([^&]+)"
        match = re.search(pattern, url)
        if match:
            timestamp = match.group(1).upper()
            try:
                seconds = float(timestamp)
            except ValueError:
                seconds = self.get_total_seconds_from_duration("PT" + timestamp)
            if seconds > 0:
                return self.get_duration_from_seconds(seconds)
        else:
            return ""

    def handler_twitch(self, url, domain, channel, network):
        """
        Queries twitch API for additional information about twitch links.
        This handler is for (www.)twitch.tv
        """
        twitch_handler_enabled = self.registryValue("twitch.enabled", channel=channel, network=network)
        if not twitch_handler_enabled:
            return self.handler_default(url, channel, network)
        twitch_client_id = self.registryValue("twitch.clientID")
        if not twitch_client_id:
            log.error("SpiffyTitles: Please set your Twitch client ID")
            return self.handler_default(url, channel, network)
        access_token = self.registryValue("twitch.accessToken")
        if not access_token:
            log.error("SpiffyTitles: Please set your Twitch Access Token")
            return self.handler_default(url, channel, network)
        url = url.split("?")[0]
        self.log.debug("SpiffyTitles: calling twitch handler for %s" % (url))
        patterns = {
            "video": {
                "pattern": r"^http(s)?:\/\/(www\.|go\.|player\.)?twitch\.tv\/"
                r"(videos/|\?video=v)(?P<video_id>[0-9]+)",
                "url": "https://api.twitch.tv/helix/videos?id={video_id}",
            },
            "clip": {
                "pattern": r"(http(s)?:\/\/clips\.twitch\.tv\/|http(s)?:\/\/"
                r"www\.twitch\.tv\/([^\/]+)\/clip\/)(?P<clip>.+)$",
                "url": "https://api.twitch.tv/helix/clips?id={clip}",
            },
            "channel": {
                "pattern": r"^http(s)?:\/\/(www\.|go\.)?twitch\.tv\/"
                r"(?P<channel_name>[^\/]+)",
                "url": "https://api.twitch.tv/helix/streams?user_login={channel_name}",
            },
        }
        for name in patterns:
            match = re.search(patterns[name]["pattern"], url)
            if match:
                link_type = name
                link_info = match.groupdict()
                data_url = patterns[name]["url"].format(**link_info)
                break
        if not match:
            self.log.debug("SpiffyTitles: twitch - no title found.")
            return self.handler_default(url, channel, network)
        bearer = "Bearer {}".format(access_token.strip())
        headers = {"Client-ID": twitch_client_id, "Authorization": bearer}
        self.log.debug("SpiffyTitles: twitch - requesting %s" % (data_url))
        try:
            request = requests.get(
                data_url, timeout=self.timeout, headers=headers, proxies=self.proxies
            )
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffytTitles: Twitch Error: {0}".format(e))
            return self.handler_default(url, channel, network)
        data = {}
        try:
            response = json.loads(request.content.decode())
        except:
            response = None
        if not response:
            log.error("SpiffyTitles: Error parsing Twitch.TV JSON response")
            return self.handler_default(url, channel, network)
        self.log.debug("SpiffyTitles: twitch - got response:\n%s" % (response))
        if "error" in response:
            log.error("SpiffyTitles: Twitch Error: {0}".format(response["error"]))
            return self.handler_default(url, channel, network)
        if link_type == "channel":
            self.log.debug("SpiffyTitles: Twitch: link_type is channel")
            if "data" in response and response["data"]:
                self.log.debug("SpiffyTitles: Twitch: Got data[0]")
                data = response["data"][0]
                link_type = "stream"
            else:
                self.log.debug("SpiffyTitles: Twitch: No data[0]")
            data_url = "https://api.twitch.tv/helix/users?login={channel_name}".format(
                **link_info
            )
            try:
                request = requests.get(
                    data_url,
                    timeout=self.timeout,
                    headers=headers,
                    proxies=self.proxies,
                )
                request.raise_for_status()
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: Twitch Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            user_data = {}
            try:
                response = json.loads(request.content.decode())
                user_data = response["data"][0]
                display_name = user_data["display_name"]
                description = user_data["description"]
                view_count = user_data["view_count"]
            except Exception as e:
                log.error(
                    "SpiffyTitles: KeyError parsing Twitch.TV JSON response: %s"
                    % (str(e))
                )
        elif link_type == "video":
            data = response
        elif link_type == "clip":
            data = response
        if not data and not user_data:
            log.error("SpiffyTitles: Twitch: Failed to get data from Twitch API")
            return self.handler_default(url, channel, network)
        log.debug("SpiffyTitles: twitch - Got data '%s'" % (data))
        twitch_template = self.get_template(
            "".join(["twitch.", link_type, "Template"]), channel, network
        )
        twitch_logo = self.get_twitch_logo(channel, network)
        if not twitch_template:
            self.log.debug("SpiffyTitles - twitch: bad template for %s" % (link_type))
            log.error("SpiffyTitles: Twitch: Got data, but template was bad")
            return self.handler_default(url, channel, network)
        if link_type == "stream":
            display_name = data["user_name"]
            game_id = data["game_id"]
            game_name = game_id
            title = data["title"]
            view_count = data["viewer_count"]
            created_at = self._time_created_at(data["started_at"])
            if game_id:
                get_game = requests.get(
                    "https://api.twitch.tv/helix/games?id={}".format(game_id),
                    timeout=self.timeout,
                    headers=headers,
                    proxies=self.proxies,
                )
                game_data = json.loads(get_game.content.decode())
                game_name = game_data["data"][0]["name"]
            template_vars = {
                "display_name": display_name,
                "game_name": game_name,
                "title": title,
                "view_count": view_count,
                "description": description,
                "created_at": created_at,
                "twitch_logo": twitch_logo,
            }
            reply = twitch_template.render(template_vars)
        elif link_type == "clip":
            data = response["data"][0]
            display_name = data["broadcaster_name"]
            data_url = "https://api.twitch.tv/helix/users?login={}".format(display_name)
            try:
                request = requests.get(
                    data_url,
                    timeout=self.timeout,
                    headers=headers,
                    proxies=self.proxies,
                )
                request.raise_for_status()
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: Twitch Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            user_data = {}
            try:
                response = json.loads(request.content.decode())
                user_data = response["data"][0]
                description = user_data["description"]
                game_id = data["game_id"]
                game_name = game_id
                title = data["title"]
                view_count = data["view_count"]
                created_at = self._time_created_at(data["created_at"])
                if game_id:
                    get_game = requests.get(
                        "https://api.twitch.tv/helix/games?id={}".format(game_id),
                        timeout=self.timeout,
                        headers=headers,
                        proxies=self.proxies,
                    )
                    game_data = json.loads(get_game.content.decode())
                    game_name = game_data["data"][0]["name"]
                template_vars = {
                    "display_name": display_name,
                    "game_name": game_name,
                    "title": title,
                    "view_count": view_count,
                    "description": description,
                    "created_at": created_at,
                    "twitch_logo": twitch_logo,
                }
                reply = twitch_template.render(template_vars)
            except Exception as e:
                self.log.error(
                    "SpiffyTitles: Error parsing Twitch.TV JSON response: %s" % (str(e))
                )
        elif link_type == "video":
            data = response["data"][0]
            display_name = data["user_name"]
            data_url = "https://api.twitch.tv/helix/users?login={}".format(display_name)
            try:
                request = requests.get(
                    data_url,
                    timeout=self.timeout,
                    headers=headers,
                    proxies=self.proxies,
                )
            except (
                requests.exceptions.RequestException,
                requests.exceptions.HTTPError,
            ) as e:
                log.error("SpiffyTitles: Twitch Error: {0}".format(e))
                return self.handler_default(url, channel, network)
            user_data = {}
            try:
                response = json.loads(request.content.decode())
                user_data = response["data"][0]
                description = user_data["description"]
                title = data["title"]
                view_count = data["view_count"]
                created_at = self._time_created_at(data["created_at"])
                duration = data["duration"]
                template_vars = {
                    "display_name": display_name,
                    "title": title,
                    "view_count": view_count,
                    "created_at": created_at,
                    "description": description,
                    "duration": duration,
                    "twitch_logo": twitch_logo,
                }
                reply = twitch_template.render(template_vars)
            except Exception as e:
                self.log.error(
                    "SpiffyTitles: Error parsing Twitch.TV JSON response: %s" % (str(e))
                )
        else:
            try:
                template_vars = {
                    "display_name": display_name,
                    "description": description,
                    "view_count": view_count,
                    "twitch_logo": twitch_logo,
                }
                reply = twitch_template.render(template_vars)
            except Exception as e:
                self.log.error(
                    "SpiffyTitles: Error parsing Twitch.TV JSON response: %s" % (str(e))
                )
        return reply

    def _time_created_at(self, s):
        """
        Return relative time delta between now and s (dt string).
        """

        try:  # timeline's created_at Tue May 08 10:58:49 +0000 2012
            ddate = time.strptime(s, "%Y-%m-%dT%H:%M:%SZ")[:-2]
        except ValueError:
            try:  # search's created_at Thu, 06 Oct 2011 19:41:12 +0000
                ddate = time.strptime(s, "%a, %d %b %Y %H:%M:%S +0000")[:-2]
            except ValueError:
                return s
        # do the math
        d = datetime.datetime.now() - datetime.datetime(*ddate, tzinfo=None)
        # now parse and return.
        if d.days:
            rel_time = "{:1d}d ago".format(abs(d.days))
        elif d.seconds > 3600:
            rel_time = "{:.1f}h ago".format(round((abs(d.seconds) / 3600), 1))
        elif 60 <= d.seconds < 3600:
            rel_time = "{:.1f}m ago".format(round((abs(d.seconds) / 60), 1))
        else:
            rel_time = "%ss ago" % (abs(d.seconds))
        return rel_time

    def get_twitch_logo(self, channel, network):
        use_bold = self.registryValue("useBold", channel, network)
        if use_bold:
            twitch_logo = "{0}\x0F\x02".format(
                self.registryValue("twitch.logo", channel, network)
            )
        else:
            twitch_logo = "{0}\x0F".format(self.registryValue("twitch.logo", channel, network))
        return twitch_logo

    def handler_imdb(self, url, info, channel, network):
        """
        Handles imdb.com links, querying the OMDB API for additional info
        Typical IMDB URL: http://www.imdb.com/title/tt2467372/
        """
        if not self.registryValue("imdb.enabled", channel=channel, network=network):
            log.debug(
                "SpiffyTitles: IMDB handler disabled. Falling back to default handler."
            )
            return self.handler_default(url, channel, network)
        apikey = self.registryValue("imdb.omdbAPI")
        result = None
        response = None
        imdb_id = None
        # Don't care about query strings
        if "?" in url:
            url = url.split("?")[0]
        # We can only accommodate a specific format of URL here
        match = re.match(r"https?:\/\/.*\.?imdb\.com\/title\/(tt[0-9]+)\/?.*", url)
        if match:
            imdb_id = match.group(1)
        if not imdb_id:
            log.error("SpiffyTitles: Invalid IMDB URL: %s" % url)
            return self.handler_default(url, channel, network)
        omdb_url = "http://www.omdbapi.com/"
        options = {"apikey": apikey, "i": imdb_id, "r": "json", "plot": "short"}
        try:
            request = requests.get(
                omdb_url, params=options, timeout=self.timeout, proxies=self.proxies
            )
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles OMDB Error: %s" % (str(e)))
        try:
            response = json.loads(request.content.decode())
            imdb_template = Template(self.registryValue("imdb.template"))
            if "Error" in response or response["Response"] != "True":
                response = None
        except:
            log.error(
                "SpiffyTitles: JSON error opening OMDB response: %s"
                % (request.content.decode())
            )
            response = None
        if response:
            imdb_template = Template(self.registryValue("imdb.template"))
            meta = None
            tomato = None
            for rating in response["Ratings"]:
                if rating["Source"] == "Rotten Tomatoes":
                    tomato = rating["Value"]
                if rating["Source"] == "Metacritic":
                    meta = "{0}%".format(rating["Value"].split("/")[0])
            template_vars = {
                "title": response.get("Title"),
                "year": response.get("Year"),
                "country": response.get("Country"),
                "director": response.get("Director"),
                "plot": response.get("Plot"),
                "imdb_id": response.get("imdbID"),
                "imdb_rating": response.get("imdbRating"),
                "tomatoMeter": tomato,
                "metascore": meta,
                "released": response.get("Released"),
                "genre": response.get("Genre"),
                "awards": response.get("Awards"),
                "actors": response.get("Actors"),
                "rated": response.get("Rated"),
                "runtime": response.get("Runtime"),
                "writer": response.get("Writer"),
                "votes": response.get("imdbVotes"),
                "website": response.get("Website"),
                "language": response.get("Language"),
                "box_office": response.get("BoxOffice"),
                "production": response.get("Production"),
                "poster": response.get("Poster"),
                "imdb_logo": self.get_imdb_logo(channel, network),
            }
            result = imdb_template.render(template_vars)
        if result:
            return result
        else:
            log.debug("SpiffyTitles: IMDB handler failed. calling default handler")
            return self.handler_default(url, channel, network)

    def get_imdb_logo(self, channel, network):
        use_bold = self.registryValue("useBold", channel, network)
        if use_bold:
            imdb_logo = "{0}\x0F\x02".format(self.registryValue("imdb.logo", channel, network))
        else:
            imdb_logo = "{0}\x0F".format(self.registryValue("imdb.logo", channel, network))
        return imdb_logo

    def handler_wikipedia(self, url, domain, channel, network):
        """
        Queries wikipedia API for article extracts.
        """
        wikipedia_handler_enabled = self.registryValue(
            "wikipedia.enabled", channel=channel, network=network
        )
        if not wikipedia_handler_enabled:
            self.log.debug("SpiffyTitles: wikipedia handler disabled, will try default/url scrape")
            return self.handler_default(url, channel, network)

        if wikipediaapi is None:
            self.log.error("SpiffyTitles: wikipedia-api library not installed")
            return self.handler_default(url, channel, network)

        info = urlparse(url)
        pattern = r"/(?:w(?:iki))/(?P<page>[^/]+)$"
        match = re.search(pattern, info.path)
        if not match:
            self.log.debug("SpiffyTitles: no wikipedia page in URL")
            return None
        
        # obtain the part of the path after '/wiki/'.  This handles
        # translations, unicode and other path quirks more reliably than
        # using the regex capture.
        if info.path.startswith("/wiki/"):
            page_title = info.path.split("/wiki/", 1)[1]
        else:
            page_title = match.group("page")
        page_title = unquote(page_title).replace("_", " ")

        # language is the first component of the hostname (e.g. en.wikipedia.org)
        lang = info.netloc.split(".")[0]

        try:
            wiki = wikipediaapi.Wikipedia(language=lang, user_agent="Limnoria IRC bot, SpiffyTitles plugin/0.2 (https://github.com/matiasw) wikipedia-api/0.10.2")
            page = wiki.page(page_title)
        except Exception as e:
            self.log.error("SpiffyTitles: wikipedia-api error: %s" % e)
            return self.handler_default(url, channel, network)

        if not page or not page.exists():
            self.log.debug("SpiffyTitles: page does not exist, falling back")
            title = self.handler_default(url, channel, network)
            return title

        extract = page.summary
        max_chars = self.registryValue("wikipedia.maxChars", channel=channel, network=network)
        if max_chars and len(extract) > max_chars:
            extract = extract[: max_chars - 3].rsplit(" ", 1)[0].rstrip(",.") + "..."
        extract_template = self.registryValue(
            "wikipedia.extractTemplate", channel=channel, network=network
        )
        wikipedia_template = Template(extract_template)
        return wikipedia_template.render({"title": page.title,
                                          "extract": extract})

    def _get_reddit_auth_headers(self):
        """
        Returns headers suitable for Reddit API requests.

        When reddit.clientId and reddit.clientSecret are both configured the
        plugin authenticates via OAuth2 "application-only / client_credentials"
        flow and returns an Authorization bearer header.  The token is cached
        on the instance and refreshed automatically when it expires.

        When credentials are absent a plain User-Agent header is returned so
        that the handler falls back to unauthenticated public API access.
        """
        client_id = self.registryValue("reddit.clientId")
        client_secret = self.registryValue("reddit.clientSecret")

        if not client_id or not client_secret:
            return {"User-Agent": self.get_user_agent()}, False

        # Check cached token (we store expiry as a UTC timestamp)
        now = time.time()
        cached = getattr(self, "_reddit_oauth_token", None)
        if cached and cached.get("expires_at", 0) > now + 60:
            return {
                "User-Agent": self.get_user_agent(),
                "Authorization": "Bearer {}".format(cached["access_token"]),
            }, True

        # Fetch a fresh token
        try:
            r = requests.post(
                "https://www.reddit.com/api/v1/access_token",
                auth=(client_id, client_secret),
                data={"grant_type": "client_credentials"},
                headers={"User-Agent": self.get_user_agent()},
                timeout=self.timeout,
                proxies=self.proxies,
            )
            r.raise_for_status()
            token_data = json.loads(r.content.decode())
            self._reddit_oauth_token = {
                "access_token": token_data["access_token"],
                "expires_at": now + int(token_data.get("expires_in", 3600)),
            }
            self.log.debug("SpiffyTitles: obtained Reddit OAuth2 token")
            return {
                "User-Agent": self.get_user_agent(),
                "Authorization": "Bearer {}".format(token_data["access_token"]),
            }, True
        except Exception as e:
            self.log.error(
                "SpiffyTitles: Reddit OAuth2 token request failed: %s — "
                "falling back to unauthenticated requests" % e
            )
            return {"User-Agent": self.get_user_agent()}, False

    def handler_vredd(self, url, info, channel, network):
        """
        Handles v.redd.it short video URLs by resolving them to their
        parent Reddit post via api/info.json, then delegating to
        handler_reddit.

        Uses the same auth headers as handler_reddit: oauth.reddit.com
        when credentials are configured, www.reddit.com otherwise.
        """
        reddit_handler_enabled = self.registryValue(
            "reddit.enabled", channel=channel, network=network
        )
        if not reddit_handler_enabled:
            return self.handler_default(url, channel, network)

        headers, authenticated = self._get_reddit_auth_headers()
        api_host = "oauth.reddit.com" if authenticated else "www.reddit.com"
        api_url = "https://{0}/api/info.json?url={1}".format(
            api_host, quote(url, safe="")
        )
        self.log.debug(
            "SpiffyTitles: v.redd.it resolving %s via %s" % (url, api_url)
        )
        try:
            r = requests.get(
                api_url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies,
            )
            r.raise_for_status()
            data = json.loads(r.content.decode())
            children = data.get("data", {}).get("children", [])
            if not children:
                self.log.debug(
                    "SpiffyTitles: v.redd.it api/info.json returned no posts"
                )
                return self.handler_default(url, channel, network)
            post_url = "https://www.reddit.com" + children[0]["data"]["permalink"]
            self.log.debug(
                "SpiffyTitles: v.redd.it resolved to %s" % post_url
            )
            return self.handler_reddit(
                post_url, urlparse(post_url), channel, network
            )
        except Exception as e:
            self.log.error(
                "SpiffyTitles: v.redd.it handler error: %s" % e
            )
            return self.handler_default(url, channel, network)

    def handler_reddit(self, url, domain, channel, network):
        """
        Queries reddit
        """
        reddit_handler_enabled = self.registryValue("reddit.enabled", channel=channel, network=network)
        if not reddit_handler_enabled:
            return self.handler_default(url, channel, network)
        self.log.debug("SpiffyTitles: calling reddit handler for %s" % (url))

        headers, authenticated = self._get_reddit_auth_headers()
        # Authenticated requests must go to oauth.reddit.com; unauthenticated
        # ones use www.reddit.com.
        api_host = "oauth.reddit.com" if authenticated else "www.reddit.com"

        patterns = {
            "thread": {
                "pattern": r"^/r/(?P<subreddit>[^/]+)/comments/(?P<thread>[^/]+)"
                r"(?:/[^/]+/?)?$",
                "url": "https://{host}/r/{subreddit}/comments/{thread}.json",
            },
            "comment": {
                "pattern": r"^/r/(?P<subreddit>[^/]+)/comments/(?P<thread>[^/]+)/"
                r"[^/]+/(?P<comment>\w+/?)$",
                "url": (
                    "https://{host}/r/{subreddit}/comments/{thread}/x/"
                    "{comment}.json"
                ),
            },
            "user": {
                "pattern": r"^/u(?:ser)?/(?P<user>[^/]+)/?$",
                "url": "https://{host}/user/{user}/about.json",
            },
        }
        info = urlparse(url)
        if re.match(r"^/r/[^/]+/s/[^/]+/?$", info.path):
            redirect_headers = {
                "User-Agent": headers.get("User-Agent") or self.get_user_agent()
            }
            self.log.debug(
                "SpiffyTitles: following Reddit short-link redirect for %s" % url
            )
            try:
                request = requests.get(
                    url,
                    headers=redirect_headers,
                    timeout=self.timeout,
                    proxies=self.proxies,
                    allow_redirects=True,
                )
                request.raise_for_status()
                resolved_url = request.url
                resolved_info = urlparse(resolved_url)
                if not re.match(
                    r"^/r/[^/]+/comments/[^/]+(?:/[^/]+/?)?$",
                    resolved_info.path,
                ):
                    self.log.debug(
                        "SpiffyTitles: Reddit short link did not resolve to a thread"
                    )
                    return self.handler_default(url, channel, network)
                self.log.debug(
                    "SpiffyTitles: Reddit short link resolved to %s" % resolved_url
                )
                return self.handler_reddit(
                    resolved_url, urlparse(resolved_url), channel, network
                )
            except (
                requests.exceptions.RequestException,
                ValueError,
                AttributeError,
                IndexError,
            ) as e:
                self.log.error(
                    "SpiffyTitles: Reddit short link resolution failed: %s" % e
                )
                return self.handler_default(url, channel, network)

        for name in patterns:
            match = re.search(patterns[name]["pattern"], info.path)
            if match:
                link_type = name
                link_info = match.groupdict()
                data_url = patterns[name]["url"].format(host=api_host, **link_info)
                break
        if not match:
            self.log.debug("SpiffyTitles: no title found.")
            return self.handler_default(url, channel, network)
        self.log.debug("SpiffyTitles: requesting %s" % (data_url))
        try:
            request = requests.get(
                data_url, headers=headers, timeout=self.timeout, proxies=self.proxies
            )
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: Reddit Error: {0}".format(e))
        data = {}
        extract = ""
        response = None
        try:
            response = json.loads(request.content.decode())
        except Exception as e:
            self.log.error("SpiffyTitles: Error parsing Reddit JSON response: %s" % (str(e)))

        if response:
            try:
                if link_type == "thread":
                    data = response[0]["data"]["children"][0]["data"]
                if link_type == "comment":
                    data = response[1]["data"]["children"][0]["data"]
                    data["title"] = response[0]["data"]["children"][0]["data"]["title"]
                if link_type == "user":
                    data = response["data"]
            except KeyError as e:
                self.log.error(
                    "SpiffyTitles: KeyError parsing Reddit JSON response: %s" % (str(e))
                )
                data = {}
        if not data:
            self.log.debug("SpiffyTitles: Reddit JSON parse failed, trying oEmbed fallback")
            try:
                oembed_url = (
                    "https://www.reddit.com/oembed?url=%s"
                    % quote(url, safe="")
                )
                request = requests.get(
                    oembed_url,
                    headers=headers,
                    timeout=self.timeout,
                    proxies=self.proxies,
                )
                request.raise_for_status()
                oembed = json.loads(request.content.decode())
                # Extract subreddit from URL for oEmbed fallback
                info = urlparse(url)
                subreddit_match = re.search(r"^/r/([^/]+)", info.path)
                subreddit = subreddit_match.group(1) if subreddit_match else ""
                return "%s (by %s on %s %s)" % (
                    oembed.get("title"),
                    oembed.get("author_name", ""),
                    oembed.get("provider_name", "Reddit"),
                    "r/" + subreddit,
                )
            except Exception as e:
                self.log.error("SpiffyTitles: Reddit oEmbed fallback failed: %s" % e)
                # Continue to default fallback
                self.log.debug("SpiffyTitles: falling back to default handler")
                return self.handler_default(url, channel, network)

        if data:
            today = datetime.datetime.now().date()
            created = datetime.datetime.fromtimestamp(data["created_utc"]).date()
            age_days = (today - created).days
            if age_days == 0:
                age = "today"
            elif age_days == 1:
                age = "yesterday"
            else:
                age = "{}d".format(age_days % 365)
                if age_days > 365:
                    age = "{}y, ".format(age_days // 365) + age
                age = age + " ago"
            if link_type == "thread":
                link_type = "linkThread"
                if data["is_self"]:
                    link_type = "textThread"
                    data["url"] = ""
                    extract = data.get("selftext", "")
            if link_type == "comment":
                extract = data.get("body", "")
            link_type_template = self.registryValue(
                "reddit." + link_type + "Template", channel=channel, network=network
            )
            reddit_template = Template(link_type_template)
            template_vars = {
                "id": data.get("id", ""),
                "user": data.get("name", ""),
                "gold": (data.get("is_gold", False) is True),
                "mod": (data.get("is_mod", False) is True),
                "author": data.get("author", ""),
                "subreddit": data.get("subreddit", ""),
                "url": data.get("url", ""),
                "title": data.get("title", ""),
                "domain": data.get("domain", ""),
                "score": data.get("score", 0),
                "percent": "{}%".format(int(data.get("upvote_ratio", 0) * 100)),
                "comments": "{:,}".format(data.get("num_comments", 0)),
                "created": created.strftime("%Y-%m-%d"),
                "age": age,
                "link_karma": "{:,}".format(data.get("link_karma", 0)),
                "comment_karma": "{:,}".format(data.get("comment_karma", 0)),
                "extract": "%%extract%%",
            }
            reply = reddit_template.render(template_vars)
            if extract:
                max_chars = self.registryValue("reddit.maxChars", channel=channel, network=network)
                max_extract_chars = max_chars + len("%%extract%%") - len(reply)
                if len(extract) > max_extract_chars:
                    extract = (
                        extract[: max_extract_chars - 3].rsplit(" ", 1)[0].rstrip(",.")
                        + "..."
                    )
            template_vars["extract"] = extract
            reply = reddit_template.render(template_vars)
            return reply
        else:
            self.log.debug("SpiffyTitles: falling back to default handler")
            return self.handler_default(url, channel, network)

    def handler_hackernews(self, url, info, channel, network):
        """
        Queries the Hacker News API for item titles and comment pages.
        """
        self.log.debug("SpiffyTitles: calling hackernews handler for %s" % (url,))
        item_id = None
        if info.path == "/item":
            params = dict(parse_qsl(info.query))
            item_id = params.get("id")
        elif info.path.startswith("/item/"):
            item_id = info.path.split("/")[-1]
        if not item_id or not re.match(r"^\d+$", item_id):
            self.log.debug("SpiffyTitles: could not parse Hacker News item id from %s" % (url,))
            return self.handler_default(url, channel, network)

        headers = self.get_headers(channel, network)
        api_url = "https://hacker-news.firebaseio.com/v0/item/%s.json" % item_id
        self.log.debug("SpiffyTitles: requesting %s" % api_url)
        try:
            request = requests.get(
                api_url,
                headers=headers,
                timeout=self.timeout,
                proxies=self.proxies,
            )
            request.raise_for_status()
            item = json.loads(request.content.decode())
        except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
            log.error("SpiffyTitles: Hacker News Error: {0}".format(e))
            return self.handler_default(url, channel, network)

        if not item:
            self.log.debug("SpiffyTitles: Hacker News API returned no data for %s" % item_id)
            return self.handler_default(url, channel, network)

        # Follow comment/pollopt parents to the story/poll/job title.
        item_type = item.get("type")
        while item_type in ("comment", "pollopt") and item.get("parent"):
            parent_id = item["parent"]
            parent_api_url = "https://hacker-news.firebaseio.com/v0/item/%s.json" % parent_id
            self.log.debug("SpiffyTitles: requesting parent item %s" % parent_api_url)
            try:
                request = requests.get(
                    parent_api_url,
                    headers=headers,
                    timeout=self.timeout,
                    proxies=self.proxies,
                )
                request.raise_for_status()
                item = json.loads(request.content.decode())
            except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
                log.error("SpiffyTitles: Hacker News Error fetching parent item: {0}".format(e))
                break
            if not item:
                break
            item_type = item.get("type")

        title = item.get("title") if item else None
        if title and item_type in ("story", "poll", "job"):
            return "%s | Hacker News" % title

        if item_type == "comment":
            author = item.get("by", "")
            comment_text = item.get("text", "")
            comment_text = re.sub(r"\s+", " ", comment_text).strip()
            if len(comment_text) > 140:
                comment_text = comment_text[:137].rsplit(" ", 1)[0].rstrip(".,") + "..."
            if author:
                return "Comment by %s on Hacker News: %s" % (author, comment_text)
            return "Hacker News comment: %s" % (comment_text,)

        self.log.debug("SpiffyTitles: Hacker News handler could not build a title for %s" % (url,))
        return self.handler_default(url, channel, network)

    def is_valid_imgur_id(self, input):
        """
        Tests if input matches the typical imgur id, which seems to be alphanumeric.
        Images, galleries, and albums all share their format in their identifier.
        """
        match = re.match(r"[a-z0-9]+", input, re.IGNORECASE)
        if match:
            return match
        else:
            return

    def handler_imgur(self, url, info, channel, network):
        """
        Queries imgur API for additional information about imgur links.
        This handler is for any imgur.com domain.
        """
        log.debug("SpiffyTitles: handler_imgur called with URL: %s, path: %s" % (url, info.path))
        is_album = info.path.startswith("/a/") or info.path.startswith("/gallery/")
        log.debug("SpiffyTitles: is_album = %s" % is_album)
        result = None
        if is_album:
            result = self.handler_imgur_album(url, info, channel, network)
        else:
            result = self.handler_imgur_image(url, info, channel, network)
        log.debug("SpiffyTitles: handler_imgur returning: %s" % result)
        return result

    def handler_imgur_album(self, url, info, channel, network):
        """
        Handles retrieving information about albums from scraping the imgur page.
        """
        log.debug("SpiffyTitles: handler_imgur_album called with URL: %s" % url)
        if not self.registryValue("imgur.enabled", channel=channel, network=network):
            log.debug("SpiffyTitles: imgur not enabled")
            return self.handler_default(url, channel, network)
        
        try:
            log.debug("SpiffyTitles: fetching URL: %s" % url)
            request = requests.get(url, timeout=self.timeout, proxies=self.proxies, headers={
                'User-Agent': self.get_user_agent()
            })
            request.raise_for_status()
            log.debug("SpiffyTitles: request successful, content length: %d" % len(request.content))
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: Imgur Error: {0}".format(e))
            return self.handler_default(url, channel, network)
        
        soup = BeautifulSoup(request.content, 'html.parser')
        script_tag = soup.find('script', string=lambda text: text and 'window.postDataJSON' in text)
        log.debug("SpiffyTitles: script_tag found: %s" % (script_tag is not None))
        if script_tag:
            script_content = script_tag.string
            # Find the start of the JSON string
            start = script_content.find('window.postDataJSON="') + len('window.postDataJSON="')
            # Find the end - the last \" before the closing ;
            end = script_content.rfind('";')
            json_str = script_content[start:end]
            log.debug("SpiffyTitles: extracted JSON length: %d" % len(json_str))
            # The JSON is double-escaped in HTML, decode it
            import codecs
            json_str = codecs.decode(json_str, 'unicode_escape')
            log.debug("SpiffyTitles: decoded JSON length: %d" % len(json_str))
            try:
                album_data = json.loads(json_str)
                log.debug("SpiffyTitles: parsed JSON successfully, title: %s" % album_data.get("title"))
                    
                album_template = self.registryValue("imgur.albumTemplate", channel=channel, network=network)
                imgur_album_template = Template(album_template)
                compiled_template = imgur_album_template.render(
                    {
                        "title": album_data.get("title"),
                        "section": album_data.get("tags", [{}])[0].get("display") if album_data.get("tags") else None,
                        "view_count": "{:,}".format(album_data.get("view_count", 0)),
                        "image_count": "{:,}".format(album_data.get("image_count", 0)),
                        "nsfw": album_data.get("is_mature", False),
                        "description": album_data.get("description"),
                    }
                )
                log.debug("SpiffyTitles: rendered template: %s" % compiled_template)
                return compiled_template
            except (json.JSONDecodeError, KeyError) as e:
                log.error("SpiffyTitles: Error parsing imgur JSON: {0}".format(e))
                return self.handler_default(url, channel, network)
        
        # Fallback to default if no JSON found
        return self.handler_default(url, channel, network)

    def handler_imgur_image(self, url, info, channel, network):
        """
        Handles retrieving information about images from scraping the imgur page.
        For direct images (i.imgur.com), converts to imgur.com page and scrapes.
        For imgur.com/image_id, scrapes metadata.
        """
        log.debug("SpiffyTitles: handler_imgur_image called with URL: %s, netloc: %s" % (url, info.netloc))
        if not self.registryValue("imgur.enabled", channel=channel, network=network):
            log.debug("SpiffyTitles: imgur not enabled")
            return self.handler_default(url, channel, network)

        image_id = info.path.lstrip("/").split("/")[0].split(".")[0]
        if info.netloc == "i.imgur.com":
            url = f"https://imgur.com/{image_id}"
            log.debug("SpiffyTitles: converted i.imgur.com URL to: %s" % url)

        view_count = None
        title = None
        width = height = None
        readable_file_size = None

        try:
            log.debug("SpiffyTitles: fetching URL: %s" % url)
            request = requests.get(
                url,
                timeout=self.timeout,
                proxies=self.proxies,
                headers={
                    'User-Agent': self.get_user_agent()
                },
            )
            request.raise_for_status()
            log.debug("SpiffyTitles: request successful, content length: %d" % len(request.content))
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: Imgur Error: {0}".format(e))
            return self.handler_default(url, channel, network)

        soup = BeautifulSoup(request.content, 'html.parser')
        og_title = soup.find('meta', property='og:title')
        if og_title and og_title.get('content') and og_title['content'] != 'imgur.com':
            title = og_title['content']

        og_image_width = soup.find('meta', property='og:image:width')
        og_image_height = soup.find('meta', property='og:image:height')
        if og_image_width:
            width = og_image_width.get('content')
        if og_image_height:
            height = og_image_height.get('content')

        og_image = soup.find('meta', property='og:image')
        if og_image and og_image.get('content'):
            image_url = og_image['content']
        else:
            image_url = f"https://i.imgur.com/{image_id}.jpeg"

        file_size = self.get_image_file_size(image_url)
        readable_file_size = self.get_readable_file_size(file_size) if file_size else None

        embed_url = f"https://imgur.com/{image_id}/embed"
        try:
            log.debug("SpiffyTitles: fetching embed URL for views: %s" % embed_url)
            embed_request = requests.get(
                embed_url,
                timeout=self.timeout,
                proxies=self.proxies,
                headers={
                    'User-Agent': self.get_user_agent()
                },
            )
            embed_request.raise_for_status()
            embed_soup = BeautifulSoup(embed_request.content, 'html.parser')
            views_tag = embed_soup.find('a', id='views')
            if views_tag:
                label = views_tag.find('span', class_='label')
                if label and label.string:
                    view_count = label.string.strip().replace(',', '')
                    log.debug('SpiffyTitles: extracted view count from embed: %s' % view_count)
        except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
            log.debug("SpiffyTitles: embed view count fetch failed: %s" % e)

        channel_template = self.registryValue("imgur.imageTemplate", channel=channel, network=network)
        imgur_template = Template(channel_template)
        compiled_template = imgur_template.render(
            {
                "title": title,
                "width": width,
                "height": height,
                "file_size": readable_file_size or "",
                "view_count": "{:,}".format(int(view_count)) if view_count and view_count.isdigit() else None,
                "nsfw": False,
                "type": "image/jpeg",
                "section": None,
                "age": None,
            }
        )
        log.debug("SpiffyTitles: rendered image template from HTML: %s" % compiled_template)
        return compiled_template

    def handler_twitter(self, url, info, channel, network):
        if not self.registryValue("twitter.enabled", channel, network):
            return self.handler_default(url, channel, network)
        api_url = "https://publish.twitter.com/oembed?url={0}&omit_script=True".format(
            url
        )
        try:
            request = requests.get(api_url, timeout=self.timeout, proxies=self.proxies)
            request.raise_for_status()
        except (
            requests.exceptions.RequestException,
            requests.exceptions.HTTPError,
        ) as e:
            log.error("SpiffyTitles: Twitter Error: {0}".format(e))
            return self.handler_default(url, channel, network)
        response = None
        try:
            response = json.loads(request.content.decode())
        except:
            log.error("SpiffyTitles: Error reading Twitter JSON response")
            return self.handler_default(url, channel, network)
        results = {}
        soup = BeautifulSoup(response["html"])
        results["text"] = soup.get_text(" ").strip()
        match = re.match(r"(.*) — (.*) \((.*)\) (.*)", results["text"])
        if match:
            results["content"] = match.group(1)
            results["name"] = match.group(2)
            results["nick"] = match.group(3)
            results["date"] = match.group(4)
        template = Template(self.registryValue("twitter.template", channel, network))
        title = template.render(results).strip()
        if title:
            return title
        else:
            return self.handler_default(url, channel, network)

    def t(self, irc, msg, args, query):
        """
        Retrieves title for a URL on demand
        """
        channel = msg.channel
        title = None
        try:
            title = self.get_title_by_url(query, channel, irc.network)
        except:
            pass
        if title:
            irc.reply(title)
        else:
            return

    t = wrap(t, ["text"])


Class = SpiffyTitles


def reload():
    """Provide Limnoria's package reload hook with this module."""
    return sys.modules[__name__]
