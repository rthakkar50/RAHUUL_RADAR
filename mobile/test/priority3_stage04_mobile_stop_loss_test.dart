import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/order_model.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/order_repository.dart';
import 'package:mobile/presentation/screens/orders/order_entry_screen.dart';
import 'package:mobile/presentation/screens/orders/order_entry_sheet.dart';

class _RecordingOrderRepository extends OrderRepository {
  final List<Map<String, dynamic>> executeCalls = [];
  bool shouldReturnPreview = true;

  @override
  Future<OrderPreviewModel> getOrderPreview({
    required String symbol,
    required String action,
    required int quantity,
    required String orderType,
    double price = 0.0,
    double triggerPrice = 0.0,
    String product = 'I',
  }) async {
    return OrderPreviewModel(
      symbol: symbol,
      exchange: 'NSE',
      action: action,
      orderType: orderType,
      product: product,
      quantity: quantity,
      price: price,
      triggerPrice: triggerPrice,
      tradeValue: price * quantity,
      estimatedMargin: price * quantity * 0.2,
      brokerage: 20.0,
      taxesAndCharges: 25.0,
      totalCost: price * quantity * 0.2 + 25.0,
      timestamp: '2026-12-11T12:00:00',
    );
  }

  @override
  Future<OrderExecutionResultModel> executeOrder({
    required String symbol,
    required String action,
    required int quantity,
    required String orderType,
    double price = 0.0,
    double triggerPrice = 0.0,
    double? stopLoss,
    String product = 'I',
    bool confirmed = true,
  }) async {
    executeCalls.add({
      'symbol': symbol,
      'action': action,
      'quantity': quantity,
      'orderType': orderType,
      'price': price,
      'triggerPrice': triggerPrice,
      'stopLoss': stopLoss,
      'product': product,
      'confirmed': confirmed,
    });
    return OrderExecutionResultModel(
      success: true,
      orderId: 'ORD_TEST_001',
      status: 'SUBMITTED',
      symbol: symbol,
      action: action,
      quantity: quantity,
      price: price,
      auditId: 'AUD_001',
      latencyMs: 12.0,
      timestamp: '2026-12-11T12:00:00',
    );
  }
}

void main() {
  group('Priority 3 Stage 04 — OrderRepository stop_loss contract', () {
    test('BUY request serializes exact stop_loss and keeps triggerPrice independent', () async {
      Uri? capturedUri;
      Map<String, dynamic>? capturedJson;

      final client = MockClient((request) async {
        capturedUri = request.url;
        capturedJson = jsonDecode(request.body) as Map<String, dynamic>;
        return http.Response(
          jsonEncode({
            'success': true,
            'order_id': 'ORD_101',
            'status': 'SUBMITTED',
            'symbol': 'RELIANCE',
            'action': 'BUY',
            'quantity': 10,
            'price': 2500.0,
            'audit_id': 'AUD_101',
            'latency_ms': 10.0,
            'timestamp': '2026-12-11T12:00:00',
          }),
          200,
        );
      });

      final repo = OrderRepository(client: client);
      final res = await repo.executeOrder(
        symbol: 'RELIANCE',
        action: 'BUY',
        quantity: 10,
        orderType: 'SL',
        price: 2500.0,
        triggerPrice: 2495.0,
        stopLoss: 2450.25,
        product: 'I',
      );

      expect(res.orderId, 'ORD_101');
      expect(capturedUri.toString(), endsWith('/orders/execute'));
      expect(capturedUri.toString(), isNot(contains('paper-trading')));
      expect(capturedJson, {
        'symbol': 'RELIANCE',
        'action': 'BUY',
        'quantity': 10,
        'order_type': 'SL',
        'price': 2500.0,
        'trigger_price': 2495.0,
        'product': 'I',
        'confirmed': true,
        'stop_loss': 2450.25,
      });
    });

    test('OrderRepository rejects zero, negative, NaN, and infinite stopLoss', () async {
      final client = MockClient((_) async => throw StateError('Should not call HTTP'));
      final repo = OrderRepository(client: client);

      for (final badSl in [0.0, -5.0, double.nan, double.infinity, double.negativeInfinity]) {
        await expectLater(
          () => repo.executeOrder(
            symbol: 'RELIANCE',
            action: 'BUY',
            quantity: 10,
            orderType: 'MARKET',
            stopLoss: badSl,
          ),
          throwsArgumentError,
        );
      }

      for (final badSellSl in [-1.0, double.nan, double.infinity]) {
        await expectLater(
          () => repo.executeOrder(
            symbol: 'RELIANCE',
            action: 'SELL',
            quantity: 10,
            orderType: 'MARKET',
            stopLoss: badSellSl,
          ),
          throwsArgumentError,
        );
      }
    });

    test('SELL exit omits stop_loss when null without fabricating a value', () async {
      Map<String, dynamic>? capturedJson;
      final client = MockClient((request) async {
        capturedJson = jsonDecode(request.body) as Map<String, dynamic>;
        return http.Response(
          jsonEncode({
            'success': true,
            'order_id': 'ORD_EXIT_102',
            'status': 'SUBMITTED',
            'symbol': 'RELIANCE',
            'action': 'SELL',
            'quantity': 10,
            'price': 0.0,
            'audit_id': 'AUD_102',
            'latency_ms': 8.0,
            'timestamp': '2026-12-11T12:00:00',
          }),
          200,
        );
      });

      final repo = OrderRepository(client: client);
      await repo.executeOrder(
        symbol: 'RELIANCE',
        action: 'SELL',
        quantity: 10,
        orderType: 'MARKET',
      );

      expect(capturedJson, isNotNull);
      expect(capturedJson!.containsKey('stop_loss'), isFalse);
      expect(capturedJson!['action'], 'SELL');
    });
  });

  group('Priority 3 Stage 04 — OrderEntryScreen stop_loss integration', () {
    testWidgets('BUY forwards exact _slController value as stopLoss and keeps triggerPrice separate',
        (tester) async {
      final repo = _RecordingOrderRepository();
      final scan = ScanResultModel(
        symbol: 'INFY',
        company: 'Infosys Ltd',
        sector: 'IT',
        signal: 'BUY',
        price: 1500.0,
        stopLoss: 1465.5,
        target1: 1580.0,
        trend: 'BULLISH',
        volume: 'HIGH',
        riskReward: '1:2.3',
        tradeGrade: 'A',
        riskGrade: 'LOW',
        timestamp: '2026-12-11T12:00:00',
      );

      await tester.pumpWidget(
        MaterialApp(home: OrderEntryScreen(scanResult: scan, orderRepository: repo)),
      );

      final submitBtn = find.text('SUBMIT BUY ORDER');
      await tester.ensureVisible(submitBtn);
      await tester.tap(submitBtn);
      await tester.pumpAndSettle();

      expect(find.text('Confirm BUY Order'), findsOneWidget);
      await tester.tap(find.text('Confirm & Submit'));
      await tester.pumpAndSettle();

      expect(repo.executeCalls.length, 1);
      final call = repo.executeCalls.first;
      expect(call['symbol'], 'INFY');
      expect(call['action'], 'BUY');
      expect(call['stopLoss'], 1465.5);
      expect(call['triggerPrice'], 0.0);
    });

    testWidgets('BUY blocks missing, zero, negative, NaN, and Infinity Stop Loss',
        (tester) async {
      final repo = _RecordingOrderRepository();
      await tester.pumpWidget(
        MaterialApp(home: OrderEntryScreen(orderRepository: repo)),
      );

      final slField = find.widgetWithText(TextField, 'Stop Loss (₹)');
      for (final badInput in ['', '0', '0.00', '-25', 'NaN', 'Infinity']) {
        await tester.enterText(slField, badInput);
        await tester.pump();

        final submitBtn = find.text('SUBMIT BUY ORDER');
        await tester.ensureVisible(submitBtn);
        await tester.tap(submitBtn);
        await tester.pumpAndSettle();

        expect(find.text('Confirm BUY Order'), findsNothing);
        expect(repo.executeCalls, isEmpty);
        expect(
          find.text('Invalid Stop Loss: BUY orders require a finite positive Stop Loss.'),
          findsOneWidget,
        );
        ScaffoldMessenger.of(tester.element(slField)).clearSnackBars();
        await tester.pumpAndSettle();
      }
    });

    testWidgets('SELL exit allows empty Stop Loss without fabricating', (tester) async {
      final repo = _RecordingOrderRepository();
      await tester.pumpWidget(
        MaterialApp(home: OrderEntryScreen(orderRepository: repo)),
      );

      await tester.tap(find.text('SELL / SHORT'));
      await tester.pump();
      await tester.enterText(find.widgetWithText(TextField, 'Stop Loss (₹)'), '');
      await tester.pump();

      final submitSellBtn = find.text('SUBMIT SELL ORDER');
      await tester.ensureVisible(submitSellBtn);
      await tester.tap(submitSellBtn);
      await tester.pumpAndSettle();
      expect(find.text('Confirm SELL Order'), findsOneWidget);

      await tester.tap(find.text('Confirm & Submit'));
      await tester.pumpAndSettle();

      expect(repo.executeCalls.length, 1);
      expect(repo.executeCalls.first['action'], 'SELL');
      expect(repo.executeCalls.first['stopLoss'], isNull);
    });
  });

  group('Priority 3 Stage 04 — OrderEntrySheet stop_loss integration', () {
    testWidgets('BUY requires positive finite Stop Loss and keeps triggerPrice separate',
        (tester) async {
      final repo = _RecordingOrderRepository();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: OrderEntrySheet(
              symbol: 'TCS',
              initialPrice: 3900.0,
              defaultAction: 'BUY',
              repository: repo,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Missing Stop Loss blocks submission
      final buyConfirmBtn = find.text('CONFIRM & PLACE BUY ORDER');
      await tester.ensureVisible(buyConfirmBtn);
      await tester.tap(buyConfirmBtn);
      await tester.pumpAndSettle();
      expect(repo.executeCalls, isEmpty);
      expect(
        find.text('Stop Loss is required and must be a finite positive number for BUY orders.'),
        findsOneWidget,
      );

      // Zero/negative/NaN Stop Loss also blocked
      final slField = find.widgetWithText(TextField, 'Stop Loss (₹) *');
      for (final badInput in ['0', '-10', 'NaN', 'Infinity']) {
        await tester.enterText(slField, badInput);
        await tester.ensureVisible(buyConfirmBtn);
        await tester.tap(buyConfirmBtn);
        await tester.pumpAndSettle();
        expect(repo.executeCalls, isEmpty);
      }

      // Switch to SL order type so Trigger Price is visible and verify separation
      final slChip = find.text('SL');
      await tester.ensureVisible(slChip);
      await tester.tap(slChip);
      await tester.pumpAndSettle();
      final triggerField = find.widgetWithText(TextField, 'Trigger Price (₹)');
      await tester.ensureVisible(triggerField);
      await tester.enterText(triggerField, '3890.0');
      await tester.ensureVisible(slField);
      await tester.enterText(slField, '3825.75');
      await tester.ensureVisible(buyConfirmBtn);
      await tester.tap(buyConfirmBtn);
      await tester.pumpAndSettle();

      expect(repo.executeCalls.length, 1);
      final call = repo.executeCalls.first;
      expect(call['symbol'], 'TCS');
      expect(call['action'], 'BUY');
      expect(call['orderType'], 'SL');
      expect(call['triggerPrice'], 3890.0);
      expect(call['stopLoss'], 3825.75);
    });

    testWidgets('SELL exit preserves optional Stop Loss and rejects negative/NaN',
        (tester) async {
      final repo = _RecordingOrderRepository();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: OrderEntrySheet(
              symbol: 'TCS',
              initialPrice: 3900.0,
              defaultAction: 'SELL',
              repository: repo,
            ),
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Negative SL rejected on SELL
      final slField = find.widgetWithText(TextField, 'Stop Loss (₹) (Optional for exit)');
      final sellConfirmBtn = find.text('CONFIRM & PLACE SELL ORDER');
      await tester.ensureVisible(slField);
      await tester.enterText(slField, '-50');
      await tester.ensureVisible(sellConfirmBtn);
      await tester.tap(sellConfirmBtn);
      await tester.pumpAndSettle();
      expect(repo.executeCalls, isEmpty);
      expect(find.text('Stop Loss must be a finite non-negative number.'), findsOneWidget);

      // Empty SL allowed for SELL exit
      await tester.ensureVisible(slField);
      await tester.enterText(slField, '');
      await tester.ensureVisible(sellConfirmBtn);
      await tester.tap(sellConfirmBtn);
      await tester.pumpAndSettle();
      expect(repo.executeCalls.length, 1);
      expect(repo.executeCalls.first['action'], 'SELL');
      expect(repo.executeCalls.first['stopLoss'], isNull);
    });
  });
}
