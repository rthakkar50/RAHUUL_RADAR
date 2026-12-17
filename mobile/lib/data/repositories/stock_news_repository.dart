import 'dart:convert';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class StockNewsArticle {
  final String title;
  final String publisher;
  final String link;
  final String publishedAt;

  const StockNewsArticle({
    required this.title,
    required this.publisher,
    required this.link,
    required this.publishedAt,
  });

  factory StockNewsArticle.fromJson(Map<String, dynamic> json) {
    return StockNewsArticle(
      title: (json['title'] ?? '').toString(),
      publisher: (json['publisher'] ?? 'Market Feed').toString(),
      link: (json['link'] ?? '').toString(),
      publishedAt: (json['published_at'] ?? '').toString(),
    );
  }
}

class StockNewsRepository {
  static final StockNewsRepository _instance = StockNewsRepository._internal();
  factory StockNewsRepository() => _instance;
  StockNewsRepository._internal();

  Future<List<StockNewsArticle>> fetchStockNews(
    String symbol, {
    http.Client? client,
    String? baseUrl,
  }) async {
    final encodedSym = Uri.encodeComponent(symbol.trim());
    final uri = Uri.parse('${baseUrl ?? ApiConfig.baseUrl}/stocks/$encodedSym/news');
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    if (response.statusCode == 200) {
      final decoded = json.decode(response.body) as Map<String, dynamic>;
      final raw = decoded['news'] as List<dynamic>? ?? const [];
      return raw
          .whereType<Map<String, dynamic>>()
          .map(StockNewsArticle.fromJson)
          .where((n) => n.title.isNotEmpty)
          .toList();
    }
    throw Exception('Failed to load stock news (HTTP ${response.statusCode}).');
  }
}
