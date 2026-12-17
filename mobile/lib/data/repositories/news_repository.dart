import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class NewsItemModel {
  final String id;
  final String title;
  final String source;
  final String timeAgo;
  final String category; // BREAKING, HIGH IMPACT, MEDIUM, LOW
  final String sentiment; // VERY BULLISH, BULLISH, NEUTRAL, BEARISH, VERY BEARISH
  final double confidencePct;
  final String affectedSymbol;
  final String sector;
  final String summary;
  final List<String> keyPoints;
  final String tradingImpact;
  final String suggestedAction;

  const NewsItemModel({
    required this.id,
    required this.title,
    required this.source,
    required this.timeAgo,
    required this.category,
    required this.sentiment,
    required this.confidencePct,
    required this.affectedSymbol,
    required this.sector,
    required this.summary,
    required this.keyPoints,
    required this.tradingImpact,
    required this.suggestedAction,
  });

  factory NewsItemModel.fromJson(Map<String, dynamic> json) {
    final rawKeyPoints = json['keyPoints'] as List<dynamic>? ?? [];
    final keyPointsList = rawKeyPoints.map((e) => e.toString()).toList();

    final rawCategory = (json['category'] ?? 'RADAR COMMENTARY').toString().trim();
    final normalizedCategory =
        rawCategory.isEmpty || rawCategory.toUpperCase() == 'BREAKING'
            ? 'RADAR COMMENTARY'
            : rawCategory;

    return NewsItemModel(
      id: (json['id'] ?? 'COMMENTARY-1').toString(),
      title: (json['title'] ?? 'Market Commentary Update').toString(),
      source: (json['source'] ?? 'RAHUUL_RADAR Market Engine').toString(),
      timeAgo: (json['timeAgo'] ?? 'Just now').toString(),
      category: normalizedCategory,
      sentiment: (json['sentiment'] ?? 'NEUTRAL').toString(),
      confidencePct: (json['confidencePct'] as num?)?.toDouble() ?? 0.0,
      affectedSymbol: (json['affectedSymbol'] ?? 'NIFTY50').toString(),
      sector: (json['sector'] ?? 'EQUITY').toString(),
      summary: (json['summary'] ?? 'No additional commentary details provided.').toString(),
      keyPoints: keyPointsList,
      tradingImpact: (json['tradingImpact'] ?? 'UNAVAILABLE').toString(),
      suggestedAction: (json['suggestedAction'] ?? 'MONITOR').toString(),
    );
  }
}

class NewsRepository {
  static final NewsRepository _instance = NewsRepository._internal();
  factory NewsRepository() => _instance;
  NewsRepository._internal();

  Future<List<NewsItemModel>> getLatestNews({
    http.Client? client,
    String? baseUrl,
  }) async {
    final url = '${baseUrl ?? ApiConfig.baseUrl}/news';
    debugPrint('[RUN-AUDIT] [NewsRepository] Fetching live AI News from: $url');

    final uri = Uri.parse(url);
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    debugPrint('[RUN-AUDIT] [NewsRepository] Response status: ${response.statusCode}');

    if (response.statusCode == 200) {
      final Map<String, dynamic> data = json.decode(response.body) as Map<String, dynamic>;
      final rawNews = data['news'] as List<dynamic>? ?? [];

      return rawNews
          .map((item) => NewsItemModel.fromJson(item as Map<String, dynamic>))
          .toList();
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for AI News (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to load AI News (HTTP ${response.statusCode}).');
  }
}
