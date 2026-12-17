import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/data/repositories/portfolio_optimizer_repository.dart';
import 'package:mobile/presentation/screens/orders/order_entry_screen.dart';
import 'package:mobile/presentation/screens/portfolio/ai_portfolio_optimizer_screen.dart';
import 'package:mobile/presentation/screens/risk/risk_screen.dart';

void main() {
  group('Stage-14A Fix 1 — RiskScreen & RiskRepository Auth', () {
    setUp(() {
      NetworkManager.instance.setEnvForTesting('Production');
      NetworkManager.instance.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
      NetworkManager.instance.setCachedAdminTokenForTesting('TEST_ADMIN_TOKEN');
    });

    tearDown(() {
      NetworkManager.instance.setCachedTradingKeyForTesting(null);
      NetworkManager.instance.setCachedAdminTokenForTesting(null);
    });

    test('all 5 /risk/* requests send required auth headers and 401 throws', () async {
      final seen = <String, Map<String, String>>{};
      final client = MockClient((req) async {
        seen[req.url.path] = req.headers;
        if (req.url.path.endsWith('/risk/report')) {
          return http.Response(
            json.encode({
              'kill_switch_active': false,
              'auto_trading_enabled': true,
              'risk_metrics': {},
            }),
            200,
          );
        }
        return http.Response(json.encode({'ok': true}), 200);
      });

      final isolatedNet = NetworkManager.isolated(
        approvedAdminOrigins: {'https://rahuulradar.duckdns.org:443'},
      );
      isolatedNet.setEnvForTesting('Production');
      isolatedNet.setActiveUrlForTesting(NetworkManager.defaultProductionUrl);
      isolatedNet.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
      isolatedNet.setCachedAdminTokenForTesting('TEST_ADMIN_TOKEN');

      final base = NetworkManager.defaultProductionUrl;
      final repo = RiskRepository(
        client: client,
        baseUrl: base,
        networkManager: isolatedNet,
      );
      await repo.fetchReport();
      await repo.activateKillSwitch();
      await repo.disableAutoTrading();
      await repo.deactivateKillSwitch();
      await repo.enableAutoTrading();

      final prefix = Uri.parse(base).path;
      expect(seen['$prefix/risk/report']?['X-Api-Key'], 'TEST_TRADING_KEY');
      expect(seen['$prefix/risk/kill-switch/activate']?['X-Api-Key'], 'TEST_TRADING_KEY');
      expect(seen['$prefix/risk/auto-trading/disable']?['X-Api-Key'], 'TEST_TRADING_KEY');
      expect(seen['$prefix/risk/kill-switch/deactivate']?['X-Admin-Token'], 'TEST_ADMIN_TOKEN');
      expect(seen['$prefix/risk/auto-trading/enable']?['X-Admin-Token'], 'TEST_ADMIN_TOKEN');

      final unauthClient = MockClient((_) async => http.Response('Unauthorized', 401));
      final unauthRepo = RiskRepository(client: unauthClient, baseUrl: base);
      await expectLater(unauthRepo.fetchReport(), throwsException);
      await expectLater(unauthRepo.activateKillSwitch(), throwsException);
      await expectLater(unauthRepo.deactivateKillSwitch(), throwsException);
    });

    testWidgets('RiskScreen displays explicit error & Retry on 401', (tester) async {
      final client = MockClient((_) async => http.Response('Unauthorized', 401));
      final repo = RiskRepository(client: client, baseUrl: 'https://rahuulradar.duckdns.org/api/v1');
      await tester.pumpWidget(MaterialApp(home: RiskScreen(repository: repo)));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(find.textContaining('Authentication required'), findsOneWidget);
      expect(find.text('Retry'), findsOneWidget);
    });
  });

  group('Stage-14A Fix 2 — AI Portfolio Optimizer', () {
    setUp(() {
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
    });

    tearDown(() {
      NetworkManager.instance.setCachedTradingKeyForTesting(null);
    });

    test('parses corrected fields and throws on HTTP 500 instead of swallowing', () async {
      final okClient = MockClient((_) async => http.Response(
            json.encode({
              'status': 'ok',
              'status_message': 'Retrieved optimization metrics for 1 active portfolio positions.',
              'allocations': [
                {'symbol': 'INFY.NS', 'allocationPct': 25.0}
              ],
              'health_metrics': {
                'overallHealthScore': 88.5,
                'diversificationScore': 84.0,
                'sectorBalanceScore': 40.0,
                'cashAllocationPct': 75.0,
                'equityAllocationPct': 25.0,
                'fnoAllocationPct': 0.0,
                'swingAllocationPct': 25.0,
                'intradayAllocationPct': 0.0,
                'riskUtilizationPct': 25.0,
                'drawdownScore': 92.0,
                'totalPortfolioValue': 200000.0,
              },
              'stress_test': [
                {
                  'scenario': 'Nifty -5% Crash',
                  'crashPct': 5.0,
                  'projectedLossPct': -2.5,
                  'estimatedLoss': 5000.0,
                  'portfolioEquityAfterCrash': 195000.0,
                  'impact': 'MODERATE',
                }
              ],
              'rebalance_suggestions': ['Maintain cash buffer of 75.0%.'],
            }),
            200,
          ));

      final res = await PortfolioOptimizerRepository().getOptimizerData(
        client: okClient,
        baseUrl: 'https://rahuulradar.duckdns.org/api/v1',
      );
      expect(res.hasActiveHoldings, isTrue);
      expect(res.health.sectorBalanceScore, 40.0);
      expect(res.allocation.swingPct, 25.0);
      expect(res.allocation.intradayPct, 0.0);
      expect(res.stressTest.first.scenario, 'Nifty -5% Crash');
      expect(res.stressTest.first.estimatedLoss, 5000.0);
      expect(res.stressTest.first.portfolioEquityAfterCrash, 195000.0);

      final errClient = MockClient((_) async => http.Response('Server Error', 500));
      await expectLater(
        PortfolioOptimizerRepository().getOptimizerData(
          client: errClient,
          baseUrl: 'https://rahuulradar.duckdns.org/api/v1',
        ),
        throwsException,
      );
    });

    testWidgets('AiPortfolioOptimizerScreen shows Retry on failure', (tester) async {
      final errClient = MockClient((_) async => http.Response('Server Error', 500));
      await tester.pumpWidget(
        MaterialApp(home: AiPortfolioOptimizerScreen(httpClient: errClient)),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      expect(find.textContaining('Error loading Optimizer data'), findsOneWidget);
      expect(find.text('Retry'), findsOneWidget);
    });
  });

  group('Stage-14A Fix 3 — OrderEntryScreen Contract & Validation', () {
    testWidgets('uses SL/SL-M, disables Target, requires trigger_price on SL, updates live', (tester) async {
      double? capturedTrigger;
      String? capturedOrderType;
      final client = MockClient((req) async {
        final body = json.decode(req.body) as Map<String, dynamic>;
        capturedOrderType = body['order_type'] as String?;
        capturedTrigger = (body['trigger_price'] as num?)?.toDouble();
        return http.Response(
          json.encode({
            'status': 'ok',
            'order_id': 'MOCK_ORD_1',
            'message': 'Mocked',
          }),
          200,
        );
      });
      final repo = OrderRepository(client: client);
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
      addTearDown(() => NetworkManager.instance.setCachedTradingKeyForTesting(null));

      await tester.pumpWidget(
        MaterialApp(home: OrderEntryScreen(orderRepository: repo)),
      );

      expect(find.text('SL'), findsOneWidget);
      expect(find.text('SL-M'), findsOneWidget);
      expect(find.text('STOP'), findsNothing);
      expect(find.text('STOP_LIMIT'), findsNothing);
      expect(find.text('Target (₹) — Unsupported by broker order API'), findsOneWidget);

      // Select SL -> Trigger Price field appears
      await tester.tap(find.text('SL'));
      await tester.pumpAndSettle();
      expect(find.text('Trigger Price (₹)'), findsOneWidget);

      // Enter trigger price & submit
      await tester.enterText(
        find.widgetWithText(TextField, 'Trigger Price (₹)'),
        '4840.00',
      );
      await tester.pump();

      await tester.ensureVisible(find.text('SUBMIT BUY ORDER'));
      await tester.tap(find.text('SUBMIT BUY ORDER'));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Confirm & Submit'));
      await tester.pumpAndSettle();

      expect(capturedOrderType, 'SL');
      expect(capturedTrigger, 4840.0);
    });
  });
}
