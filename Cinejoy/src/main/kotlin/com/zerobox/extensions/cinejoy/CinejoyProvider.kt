package com.zerobox.extensions.cinejoy

import com.lagradost.cloudstream3.*
import com.lagradost.cloudstream3.utils.*

class CinejoyProvider : MainAPI() {
    override var mainUrl = "https://cinejoy.pk"
    override var name = "Cinejoy"
    override val hasMainPage = true
    override var lang = "en"
    override val supportedTypes = setOf(TvType.Movie, TvType.TvSeries)

    override val mainPage = mainPageOf(
        "" to "Home",
        "movies" to "Movies",
        "series" to "Shows"
    )

    override suspend fun getMainPage(page: Int, request: MainPageRequest): HomePageResponse {
        val url = if (request.data.isEmpty()) mainUrl else "$mainUrl/${request.data}"
        val doc = app.get(url).document
        val boxes = doc.select("a[href*=\"/watch/\"]").mapNotNull { element ->
            val href = element.attr("href")
            val title = element.selectFirst("img")?.attr("alt") ?: element.text()
            if (title.isBlank() || href.isBlank()) return@mapNotNull null
            val poster = element.selectFirst("img")?.attr("src")
            val fixUrl = fixUrl(href)
            val isMovie = href.contains("/movie/")
            if (isMovie) {
                newMovieSearchResponse(title, fixUrl, TvType.Movie) {
                    this.posterUrl = fixUrlNull(poster)
                }
            } else {
                newTvSeriesSearchResponse(title, fixUrl, TvType.TvSeries) {
                    this.posterUrl = fixUrlNull(poster)
                }
            }
        }.distinctBy { it.url }

        return newHomePageResponse(
            arrayListOf(
                HomePageList(request.name, boxes)
            ),
            false
        )
    }

    override suspend fun search(query: String): List<SearchResponse> {
        val doc = app.get("$mainUrl/search?q=$query").document
        return doc.select("a[href*=\"/watch/\"]").mapNotNull { element ->
            val href = element.attr("href")
            val title = element.selectFirst("img")?.attr("alt") ?: element.text()
            if (title.isBlank() || href.isBlank()) return@mapNotNull null
            val poster = element.selectFirst("img")?.attr("src")
            val fixUrl = fixUrl(href)
            val isMovie = href.contains("/movie/")
            if (isMovie) {
                newMovieSearchResponse(title, fixUrl, TvType.Movie) {
                    this.posterUrl = fixUrlNull(poster)
                }
            } else {
                newTvSeriesSearchResponse(title, fixUrl, TvType.TvSeries) {
                    this.posterUrl = fixUrlNull(poster)
                }
            }
        }.distinctBy { it.url }
    }

    override suspend fun load(url: String): LoadResponse {
        val doc = app.get(url).document
        val title = doc.selectFirst("h1, title")?.text()?.substringBefore(" - ") ?: "Cinejoy"
        val poster = doc.selectFirst("meta[property=\"og:image\"]")?.attr("content")
        val desc = doc.selectFirst("meta[property=\"og:description\"]")?.attr("content")
        val isMovie = url.contains("/movie/")

        return if (isMovie) {
            newMovieLoadResponse(title, url, TvType.Movie, url) {
                this.posterUrl = fixUrlNull(poster)
                this.plot = desc
            }
        } else {
            val episodes = listOf(newEpisode(url) {
                this.name = title
                this.season = 1
                this.episode = 1
            })
            newTvSeriesLoadResponse(title, url, TvType.TvSeries, episodes) {
                this.posterUrl = fixUrlNull(poster)
                this.plot = desc
            }
        }
    }

    override suspend fun loadLinks(
        data: String,
        isCasting: Boolean,
        subtitleCallback: (SubtitleFile) -> Unit,
        callback: (ExtractorLink) -> Unit
    ): Boolean {
        val doc = app.get(data).document
        val iframes = doc.select("iframe").mapNotNull { it.attr("src").takeIf { s -> s.isNotBlank() } }
        for (iframe in iframes) {
            loadExtractor(iframe, data, subtitleCallback, callback)
        }
        return true
    }
}
