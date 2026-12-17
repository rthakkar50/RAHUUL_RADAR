import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/models/scan_response_model.dart';
import 'package:mobile/data/repositories/scanner_repository.dart';
import 'package:mobile/presentation/screens/copilot/ai_copilot_screen.dart';
import 'package:mobile/presentation/screens/forensics/ai_forensics_screen.dart';
import 'package:mobile/presentation/screens/macro/global_macro_screen.dart';
import 'package:mobile/presentation/screens/news/ai_news_screen.dart';
import 'package:mobile/presentation/screens/quant_lab/quant_lab_screen.dart';
import 'package:mobile/presentation/screens/risk/ai_risk_command_center_screen.dart';
import 'package:mobile/presentation/screens/sentinel/ai_sentinel_screen.dart';

class _FailingScannerRepo extends ScannerRepository {
  @override
  Future<ScanResponseModel> getSwingScans({String? universe}) async {
    throw Exception('Scanner unavailable (HTTP 500)');
  }
}

class _EmptyScannerRepo extends ScannerRepository {
  @override
  Future<ScanResponseModel> getSwingScans({String? universe}) async {
    return ScanResponseModel.fromJson(const {});
  }
}

void main() {
  setUp(() {
    NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
  });

  tearDown(() {
    NetworkManager.instance.setCachedTradingKeyForTesting(null);
  });

  testWidgets('1. AiRiskCommandCenterScreen: 401 -> Retry -> 200 renders live alerts', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Unauthorized', 401);
      return http.Response(
        json.encode({
          'risk_overview': {'riskGrade': 'LOW'},
          'position_heatmap': [],
          'stress_matrix': [],
          'hedge_suggestions': ['Keep 50% cash buffer'],
        }),
        200,
      );
    });
    await tester.pumpWidget(MaterialApp(home: AiRiskCommandCenterScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 401'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('Keep 50% cash buffer'), findsOneWidget);
  });

  testWidgets('2. AiForensicsScreen: 500 -> Retry -> 200 empty shows honest state', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Err', 500);
      return http.Response(json.encode({'trades': [], 'engine_evolution': [], 'ai_learning_summary': []}), 200);
    });
    await tester.pumpWidget(MaterialApp(home: AiForensicsScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 500'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.text('UNAVAILABLE'), findsOneWidget);
    expect(find.text('88.4% (HIGHLY ACCURATE)'), findsNothing);
  });

  testWidgets('3. AiNewsScreen: 403 -> Retry -> 200 renders news without fake qty/impact', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Forbidden', 403);
      return http.Response(
        json.encode({
          'news': [
            {
              'id': 'N1',
              'title': 'RBI holds repo rate steady',
              'source': 'Mint',
              'timeAgo': '5m',
              'category': 'MACRO',
              'sentiment': 'NEUTRAL',
              'affectedSymbol': 'NIFTY',
              'impactScore': 50.0,
              'suggestedAction': 'HOLD',
            }
          ]
        }),
        200,
      );
    });
    await tester.pumpWidget(MaterialApp(home: AiNewsScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 403'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.text('RBI holds repo rate steady'), findsOneWidget);
    expect(find.textContaining('Qty: 25 shares'), findsNothing);
  });

  testWidgets('4. AiSentinelScreen: 500 -> Retry -> 200 disables execution CTA', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Err', 500);
      return http.Response(
        json.encode({
          'market_mood': {'overallMood': 'NEUTRAL'},
          'ranked_opportunities': [
            {
              'symbol': 'INFY.NS',
              'signal': 'BUY',
              'aiScore': 80,
              'entry': 1500.0,
              'stopLoss': 1450.0,
              'target': 1600.0,
              'riskReward': '1:2',
              'confidencePct': 85.0,
              'recommendedQty': 10,
              'capitalRequired': 15000.0,
              'rationale': 'Test',
            }
          ],
          'daily_mission': [],
        }),
        200,
      );
    });
    await tester.pumpWidget(MaterialApp(home: AiSentinelScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 500'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    await tester.tap(find.text('Trade Plan'));
    await tester.pumpAndSettle();
    expect(find.textContaining('Manual Execution Unavailable'), findsOneWidget);
  });

  testWidgets('5. GlobalMacroScreen: 401 -> Retry -> 200 renders', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Unauth', 401);
      return http.Response(json.encode({'global_indices': [], 'commodities': [], 'economic_calendar': [], 'daily_briefing': []}), 200);
    });
    await tester.pumpWidget(MaterialApp(home: GlobalMacroScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 401'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.text('Retry'), findsNothing);
  });

  testWidgets('6. QuantLabScreen: 500 -> Retry -> 200 renders', (tester) async {
    int step = 0;
    final client = MockClient((_) async {
      step++;
      if (step == 1) return http.Response('Err', 500);
      return http.Response(json.encode({'metrics': {}, 'confidence_buckets': [], 'scanner_rankings': [], 'ai_recommendations': [], 'replays': []}), 200);
    });
    await tester.pumpWidget(MaterialApp(home: QuantLabScreen(httpClient: client)));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('HTTP 500'), findsOneWidget);

    await tester.tap(find.text('Retry'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.text('Retry'), findsNothing);
  });

  testWidgets('7. AiCopilotScreen: handles failure with Retry and empty scanner state', (tester) async {
    await tester.pumpWidget(MaterialApp(home: AiCopilotScreen(scannerRepository: _FailingScannerRepo())));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('Error loading Copilot data'), findsOneWidget);
    expect(find.text('Retry'), findsOneWidget);

    await tester.pumpWidget(MaterialApp(key: UniqueKey(), home: AiCopilotScreen(scannerRepository: _EmptyScannerRepo())));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 50));
    expect(find.textContaining('No qualified scanner setups'), findsOneWidget);
  });
}
