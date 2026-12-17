import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';

class PortfolioHealthModel {
  final double overallScore; // 0 - 100
  final double diversificationScore;
  final double sectorBalanceScore;
  final double cashPositionScore;
  final double riskUsageScore;
  final double drawdownScore;
  final String statusGrade; // EXCELLENT, GOOD, MODERATE, POOR

  const PortfolioHealthModel({
    required this.overallScore,
    required this.diversificationScore,
    required this.sectorBalanceScore,
    required this.cashPositionScore,
    required this.riskUsageScore,
    required this.drawdownScore,
    required this.statusGrade,
  });

  factory PortfolioHealthModel.fromJson(Map<String, dynamic> json) {
    final overall = (json['overallHealthScore'] as num?)?.toDouble() ?? 0.0;
    final div = (json['diversificationScore'] as num?)?.toDouble() ?? 0.0;
    final sector = (json['sectorBalanceScore'] as num?)?.toDouble() ?? div;
    return PortfolioHealthModel(
      overallScore: overall,
      diversificationScore: div,
      sectorBalanceScore: sector,
      cashPositionScore: (json['cashAllocationPct'] as num?)?.toDouble() ?? 100.0,
      riskUsageScore: (json['riskUtilizationPct'] as num?)?.toDouble() ?? 0.0,
      drawdownScore: (json['drawdownScore'] as num?)?.toDouble() ?? 100.0,
      statusGrade: overall >= 80
          ? 'EXCELLENT (HEALTHY)'
          : (overall >= 50 ? 'MODERATE RISK' : 'NO ACTIVE HOLDINGS'),
    );
  }
}

class CapitalAllocationModel {
  final double cashPct;
  final double equityPct;
  final double fnoPct;
  final double swingPct;
  final double intradayPct;

  const CapitalAllocationModel({
    required this.cashPct,
    required this.equityPct,
    required this.fnoPct,
    required this.swingPct,
    required this.intradayPct,
  });

  factory CapitalAllocationModel.fromJson(Map<String, dynamic> json) {
    return CapitalAllocationModel(
      cashPct: (json['cashAllocationPct'] as num?)?.toDouble() ?? 100.0,
      equityPct: (json['equityAllocationPct'] as num?)?.toDouble() ?? 0.0,
      fnoPct: (json['fnoAllocationPct'] as num?)?.toDouble() ?? 0.0,
      swingPct: (json['swingAllocationPct'] as num?)?.toDouble() ?? 0.0,
      intradayPct: (json['intradayAllocationPct'] as num?)?.toDouble() ?? 0.0,
    );
  }
}

class StressTestResultModel {
  final String scenario;
  final double crashPct; // 5%, 10%, 15%
  final double estimatedLoss;
  final double portfolioEquityAfterCrash;
  final String estimatedRecoveryTime;
  final String riskGrade;

  const StressTestResultModel({
    this.scenario = 'Market Stress Test',
    required this.crashPct,
    required this.estimatedLoss,
    required this.portfolioEquityAfterCrash,
    required this.estimatedRecoveryTime,
    required this.riskGrade,
  });

  factory StressTestResultModel.fromJson(
    Map<String, dynamic> json, {
    double totalEquity = 100000.0,
  }) {
    final lossPct = (json['projectedLossPct'] as num?)?.toDouble() ?? 0.0;
    final crashPct = (json['crashPct'] as num?)?.toDouble() ?? lossPct.abs();
    final estLoss = (json['estimatedLoss'] as num?)?.toDouble() ??
        (totalEquity * lossPct.abs() / 100.0);
    final eqAfter = (json['portfolioEquityAfterCrash'] as num?)?.toDouble() ??
        (totalEquity - estLoss);
    return StressTestResultModel(
      scenario: (json['scenario'] as String?) ?? 'Simulated $crashPct% Shock',
      crashPct: crashPct,
      estimatedLoss: estLoss,
      portfolioEquityAfterCrash: eqAfter,
      estimatedRecoveryTime: lossPct.abs() > 3.0 ? '7 - 10 Days' : '3 - 5 Days',
      riskGrade: (json['impact'] as String?) ?? 'LOW RISK',
    );
  }
}

class PortfolioOptimizerResponseModel {
  final PortfolioHealthModel health;
  final CapitalAllocationModel allocation;
  final List<StressTestResultModel> stressTest;
  final List<String> suggestions;
  final String statusMessage;
  final bool hasActiveHoldings;

  const PortfolioOptimizerResponseModel({
    required this.health,
    required this.allocation,
    required this.stressTest,
    required this.suggestions,
    this.statusMessage = '',
    this.hasActiveHoldings = false,
  });
}

class PortfolioOptimizerRepository {
  static final PortfolioOptimizerRepository _instance =
      PortfolioOptimizerRepository._internal();
  factory PortfolioOptimizerRepository() => _instance;
  PortfolioOptimizerRepository._internal();

  Future<PortfolioOptimizerResponseModel> getOptimizerData({
    http.Client? client,
    String? baseUrl,
  }) async {
    final url = '${baseUrl ?? ApiConfig.baseUrl}/portfolio-optimizer';
    debugPrint('[RUN-AUDIT] [PortfolioOptimizerRepository] Fetching live Portfolio Optimizer from: $url');

    final uri = Uri.parse(url);
    final headers = ApiConfig.defaultHeaders();
    final response = client != null
        ? await client.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds))
        : await http.get(uri, headers: headers).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

    debugPrint('[RUN-AUDIT] [PortfolioOptimizerRepository] Response status: ${response.statusCode}');

    if (response.statusCode == 200) {
      final Map<String, dynamic> data = json.decode(response.body) as Map<String, dynamic>;
      final healthJson = data['health_metrics'] as Map<String, dynamic>? ?? {};
      final totalEquity = (healthJson['totalPortfolioValue'] as num?)?.toDouble() ?? 100000.0;

      final health = PortfolioHealthModel.fromJson(healthJson);
      final allocation = CapitalAllocationModel.fromJson(healthJson);

      final rawStress = data['stress_test'] as List<dynamic>? ?? [];
      final stressList = rawStress
          .map((item) => StressTestResultModel.fromJson(
                item as Map<String, dynamic>,
                totalEquity: totalEquity,
              ))
          .toList();

      final rawSuggestions = data['rebalance_suggestions'] as List<dynamic>? ?? [];
      final suggestionsList = rawSuggestions.map((e) => e.toString()).toList();
      final allocations = data['allocations'] as List<dynamic>? ?? [];

      return PortfolioOptimizerResponseModel(
        health: health,
        allocation: allocation,
        stressTest: stressList,
        suggestions: suggestionsList,
        statusMessage: (data['status_message'] as String?) ?? '',
        hasActiveHoldings: allocations.isNotEmpty,
      );
    }
    if (response.statusCode == 401 || response.statusCode == 403) {
      throw Exception('Authentication required for Portfolio Optimizer (HTTP ${response.statusCode}).');
    }
    throw Exception('Failed to load Portfolio Optimizer (HTTP ${response.statusCode}).');
  }

  PortfolioHealthModel getPortfolioHealth() {
    return const PortfolioHealthModel(
      overallScore: 0.0,
      diversificationScore: 0.0,
      sectorBalanceScore: 0.0,
      cashPositionScore: 100.0,
      riskUsageScore: 0.0,
      drawdownScore: 100.0,
      statusGrade: 'NO ACTIVE HOLDINGS',
    );
  }

  CapitalAllocationModel getCapitalAllocation() {
    return const CapitalAllocationModel(
      cashPct: 100.0,
      equityPct: 0.0,
      fnoPct: 0.0,
      swingPct: 0.0,
      intradayPct: 0.0,
    );
  }

  List<StressTestResultModel> getStressTestSimulations() {
    return const [
      StressTestResultModel(
        crashPct: 5.0,
        estimatedLoss: 0.0,
        portfolioEquityAfterCrash: 100000.0,
        estimatedRecoveryTime: '0 Days',
        riskGrade: 'LOW RISK',
      ),
    ];
  }

  List<String> getRebalancingSuggestions() {
    return const [
      'No active positions detected in portfolio.',
      'Execute swing or intraday trades to activate portfolio optimization and stress testing.',
    ];
  }
}
