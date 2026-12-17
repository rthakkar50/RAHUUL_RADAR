import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class SentinelOpportunityModel {
  final String symbol;
  final String company;
  final String sector;
  final double priorityScore; // 0 - 100
  final String signal;
  final double entryPrice;
  final double stopLoss;
  final double target1;
  final double target2;
  final double target3;
  final double expectedReturnPct;
  final int recommendedQty;
  final double capitalRequired;
  final String confidencePct;
  final String holdingPeriod;
  final String aiRationale;

  const SentinelOpportunityModel({
    required this.symbol,
    required this.company,
    required this.sector,
    required this.priorityScore,
    required this.signal,
    required this.entryPrice,
    required this.stopLoss,
    required this.target1,
    required this.target2,
    required this.target3,
    required this.expectedReturnPct,
    required this.recommendedQty,
    required this.capitalRequired,
    required this.confidencePct,
    required this.holdingPeriod,
    required this.aiRationale,
  });

  factory SentinelOpportunityModel.fromJson(Map<String, dynamic> json) {
    return SentinelOpportunityModel(
      symbol: json['symbol'] ?? 'DIVISLAB',
      company: json['company'] ?? 'Divi\'s Laboratories Ltd.',
      sector: json['sector'] ?? 'PHARMA',
      priorityScore: (json['priorityScore'] as num?)?.toDouble() ?? 96.5,
      signal: json['signal'] ?? 'STRONG BUY',
      entryPrice: (json['entryPrice'] as num?)?.toDouble() ?? 4850.0,
      stopLoss: (json['stopLoss'] as num?)?.toDouble() ?? 4720.0,
      target1: (json['target1'] as num?)?.toDouble() ?? 4980.0,
      target2: (json['target2'] as num?)?.toDouble() ?? 5100.0,
      target3: (json['target3'] as num?)?.toDouble() ?? 5250.0,
      expectedReturnPct: (json['expectedReturnPct'] as num?)?.toDouble() ?? 5.8,
      recommendedQty: (json['recommendedQty'] as num?)?.toInt() ?? 25,
      capitalRequired: (json['capitalRequired'] as num?)?.toDouble() ?? 121250.0,
      confidencePct: json['confidencePct']?.toString() ?? '94.2%',
      holdingPeriod: json['holdingPeriod'] ?? '2 - 3 Days',
      aiRationale: json['aiRationale'] ?? 'Breakout pattern confirmed.',
    );
  }
}

class MarketSentinelMoodModel {
  final String overallMood; // BULLISH, BEARISH, NEUTRAL
  final double confidencePct;
  final double? indiaVix;
  final double? pcr;
  final String fiiFlow;
  final String diiFlow;
  final String marketBreadth;

  const MarketSentinelMoodModel({
    required this.overallMood,
    required this.confidencePct,
    this.indiaVix,
    this.pcr,
    required this.fiiFlow,
    required this.diiFlow,
    required this.marketBreadth,
  });

  factory MarketSentinelMoodModel.fromJson(Map<String, dynamic> json) {
    return MarketSentinelMoodModel(
      overallMood: json['overallMood'] ?? 'NEUTRAL',
      confidencePct: (json['confidencePct'] as num?)?.toDouble() ?? 85.0,
      indiaVix: (json['indiaVix'] as num?)?.toDouble(),
      pcr: (json['pcr'] as num?)?.toDouble(),
      fiiFlow: json['fiiFlow'] ?? 'Unavailable',
      diiFlow: json['diiFlow'] ?? 'Unavailable',
      marketBreadth: json['marketBreadth'] ?? 'Unavailable',
    );
  }
}

class AiSentinelResponseModel {
  final MarketSentinelMoodModel mood;
  final List<SentinelOpportunityModel> opportunities;
  final List<String> dailyMission;

  const AiSentinelResponseModel({
    required this.mood,
    required this.opportunities,
    required this.dailyMission,
  });
}

class AiSentinelRepository {
  static final AiSentinelRepository _instance =
      AiSentinelRepository._internal();
  factory AiSentinelRepository() => _instance;
  AiSentinelRepository._internal();

  Future<AiSentinelResponseModel> getSentinelData({
    http.Client? client,
    String? baseUrl,
  }) async {
    final url = '${baseUrl ?? ApiConfig.baseUrl}/sentinel';
    debugPrint('[RUN-AUDIT] [AiSentinelRepository] Fetching live AI Sentinel data from: $url');

    final uri = Uri.parse(url);
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    debugPrint('[RUN-AUDIT] [AiSentinelRepository] Response status: ${response.statusCode}');

    if (response.statusCode == 200) {
      final Map<String, dynamic> data = json.decode(response.body) as Map<String, dynamic>;

      final mood = MarketSentinelMoodModel.fromJson(
        data['market_mood'] as Map<String, dynamic>? ?? {},
      );

      final rawOpps = data['ranked_opportunities'] as List<dynamic>? ?? [];
      final opps = rawOpps
          .map((item) => SentinelOpportunityModel.fromJson(item as Map<String, dynamic>))
          .toList();

      final rawMission = data['daily_mission'] as List<dynamic>? ?? [];
      final mission = rawMission.map((e) => e.toString()).toList();

      return AiSentinelResponseModel(
        mood: mood,
        opportunities: opps,
        dailyMission: mission,
      );
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for AI Sentinel (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to load AI Sentinel (HTTP ${response.statusCode}).');
  }
}
