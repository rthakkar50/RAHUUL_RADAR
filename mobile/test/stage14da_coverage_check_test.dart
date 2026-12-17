import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/network/network_manager.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/presentation/screens/orders/order_entry_screen.dart';
import 'package:mobile/presentation/screens/portfolio/ai_portfolio_optimizer_screen.dart';
import 'package:mobile/presentation/screens/risk/risk_screen.dart';

void main() {
  group('Stage-14D-A — 1. Risk Management Coverage', () {
    setUp(() {
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
    });
    tearDown(() {
      NetworkManager.instance.setCachedTradingKeyForTesting(null);
    });

    testWidgets('HTTP 403 -> SocketException -> Retry recovers to 200 empty report', (tester) async {
      int step = 0;
      final client = MockClient((_) async {
        step++;
        if (step == 1) return http.Response('Forbidden', 403);
        if (step == 2) throw const SocketException('Connection refused');
        return http.Response(json.encode({}), 200);
      });

      final repo = RiskRepository(
        client: client,
        baseUrl: NetworkManager.defaultProductionUrl,
      );
      await tester.pumpWidget(MaterialApp(home: RiskScreen(repository: repo)));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      // Step 1: 403
      expect(find.textContaining('HTTP 403'), findsOneWidget);
      expect(find.text('Retry'), findsOneWidget);

      // Step 2: Retry -> SocketException (server unavailable)
      await tester.tap(find.text('Retry'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.textContaining('Connection refused'), findsOneWidget);

      // Step 3: Retry -> 200 empty report renders safely
      await tester.tap(find.text('Retry'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.text('Daily Risk Budget'), findsOneWidget);
      expect(find.text('Retry'), findsNothing);
    });
  });

  group('Stage-14D-A — 2. AI Portfolio Optimizer Coverage', () {
    setUp(() {
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
    });
    tearDown(() {
      NetworkManager.instance.setCachedTradingKeyForTesting(null);
    });

    testWidgets('HTTP 500 -> Retry -> empty portfolio & missing optional fields across all 4 tabs', (tester) async {
      int step = 0;
      final client = MockClient((_) async {
        step++;
        if (step == 1) return http.Response('Internal Error', 500);
        // Minimal/empty response with missing optional fields
        return http.Response(json.encode({}), 200);
      });

      await tester.pumpWidget(
        MaterialApp(home: AiPortfolioOptimizerScreen(httpClient: client)),
      );
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      // Step 1: 500 error
      expect(find.textContaining('HTTP 500'), findsOneWidget);
      await tester.tap(find.text('Retry'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 50));

      // Step 2: Empty portfolio across all 4 tabs
      expect(find.textContaining('No active holdings available'), findsOneWidget);
      for (final tabLabel in ['Allocation', 'Stress Test', 'Rebalance']) {
        await tester.tap(find.text(tabLabel));
        await tester.pumpAndSettle();
      }
      expect(tester.takeException(), isNull);
    });
  });

  group('Stage-14D-A — 3. OrderEntry Validation Matrix', () {
    testWidgets('validates qty, LIMIT price, SL/SL-M trigger, disabled Target, live summary, BUY & SELL', (tester) async {
      final calls = <Map<String, dynamic>>[];
      final client = MockClient((req) async {
        calls.add(json.decode(req.body) as Map<String, dynamic>);
        return http.Response(json.encode({'status': 'ok', 'order_id': 'M1', 'message': 'ok'}), 200);
      });
      final repo = OrderRepository(client: client);
      NetworkManager.instance.setCachedTradingKeyForTesting('TEST_TRADING_KEY');
      addTearDown(() => NetworkManager.instance.setCachedTradingKeyForTesting(null));

      await tester.binding.setSurfaceSize(const Size(800, 1400));
      addTearDown(() => tester.binding.setSurfaceSize(null));
      await tester.pumpWidget(MaterialApp(home: OrderEntryScreen(orderRepository: repo)));

      // Target field is disabled
      final targetField = tester.widget<TextField>(
        find.widgetWithText(TextField, 'Target (₹) — Unsupported by broker order API'),
      );
      expect(targetField.enabled, isFalse);

      // Live summary updates on qty change
      await tester.enterText(find.widgetWithText(TextField, 'Quantity'), '10');
      await tester.pump();
      expect(find.text('₹48500.00'), findsOneWidget); // 10 * 4850.00

      // Invalid qty = 0 rejected
      await tester.enterText(find.widgetWithText(TextField, 'Quantity'), '0');
      await tester.pump();
      await tester.ensureVisible(find.text('SUBMIT BUY ORDER'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('SUBMIT BUY ORDER'));
      await tester.pump();
      expect(find.text('Quantity must be a positive whole number.'), findsOneWidget);
      expect(calls, isEmpty);
      ScaffoldMessenger.of(tester.element(find.byType(OrderEntryScreen))).clearSnackBars();
      await tester.pumpAndSettle();

      // Restore valid qty = 10, test LIMIT requires positive price
      await tester.enterText(find.widgetWithText(TextField, 'Quantity'), '10');
      await tester.enterText(find.widgetWithText(TextField, 'Entry Price (₹)'), '0');
      await tester.pump();
      await tester.ensureVisible(find.text('SUBMIT BUY ORDER'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('SUBMIT BUY ORDER'));
      await tester.pump();
      expect(find.textContaining('LIMIT orders require a positive Limit/Entry Price'), findsOneWidget);
      expect(calls, isEmpty);
      ScaffoldMessenger.of(tester.element(find.byType(OrderEntryScreen))).clearSnackBars();
      await tester.pumpAndSettle();

      // Restore price, test SL-M requires positive trigger_price
      await tester.enterText(find.widgetWithText(TextField, 'Entry Price (₹)'), '4850.00');
      await tester.ensureVisible(find.text('SL-M'));
      await tester.tap(find.text('SL-M'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('SUBMIT BUY ORDER'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('SUBMIT BUY ORDER'));
      await tester.pump();
      expect(find.textContaining('SL-M orders require a positive Trigger Price'), findsOneWidget);
      expect(calls, isEmpty);

      // Valid SELL MARKET order reaches mock repo
      await tester.ensureVisible(find.text('SELL / SHORT'));
      await tester.tap(find.text('SELL / SHORT'));
      await tester.tap(find.text('MARKET'));
      await tester.pumpAndSettle();
      await tester.ensureVisible(find.text('SUBMIT SELL ORDER'));
      await tester.tap(find.text('SUBMIT SELL ORDER'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm & Submit'));
      await tester.pumpAndSettle();

      expect(calls.length, 1);
      expect(calls.first['action'], 'SELL');
      expect(calls.first['order_type'], 'MARKET');
      expect(calls.first['quantity'], 10);
      expect(calls.first['price'], 0.0);
    });
  });
}
