import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/core/theme/app_theme.dart';
import 'package:mobile/data/models/portfolio_model.dart';
import 'package:mobile/data/repositories/paper_trading_repository.dart';
import 'package:mobile/presentation/screens/portfolio/position_detail_screen.dart';

PositionModel _samplePosition({
  String id = 'PAPER-101',
  int qty = 10,
  String status = 'OPEN',
  double sl = 95.0,
  double target = 115.0,
}) {
  return PositionModel(
    id: id,
    symbol: 'TCS.NS',
    direction: 'BUY',
    exchange: 'NSE',
    qty: qty,
    entryPrice: 100.0,
    cmp: 105.0,
    sl: sl,
    target: target,
    unrealizedPnl: 50.0,
    usedMargin: 1000.0,
    entryTime: '2026-12-12T10:00:00',
    riskReward: '1:3.0',
    status: status,
  );
}

class _FakePaperActions extends PaperPositionCapability {
  final Completer<PositionModel>? exitCompleter;

  int exitCalls = 0;
  int halfCalls = 0;
  int slCalls = 0;
  int targetCalls = 0;

  _FakePaperActions({this.exitCompleter});

  @override
  bool get supportsExitHalf => true;

  @override
  bool get supportsModifySl => true;

  @override
  bool get supportsModifyTarget => true;

  @override
  Future<PositionModel> exitPosition(PositionModel position) async {
    exitCalls++;
    if (exitCompleter != null) return exitCompleter!.future;
    return _samplePosition(id: position.id, qty: 0, status: 'CLOSED');
  }

  @override
  Future<PositionModel> exitHalfPosition(
    PositionModel position,
    int exitQty,
  ) async {
    halfCalls++;
    return _samplePosition(
      id: position.id,
      qty: position.qty - exitQty,
      status: 'OPEN',
    );
  }

  @override
  Future<PositionModel> modifyStopLoss(
    PositionModel position,
    double newSl,
  ) async {
    slCalls++;
    return _samplePosition(
      id: position.id,
      qty: position.qty,
      sl: newSl,
      target: position.target,
    );
  }

  @override
  Future<PositionModel> modifyTarget(
    PositionModel position,
    double newTarget,
  ) async {
    targetCalls++;
    return _samplePosition(
      id: position.id,
      qty: position.qty,
      sl: position.sl,
      target: newTarget,
    );
  }
}

void main() {
  group('STAGE-09B-1 PaperTradingRepository.closePosition', () {
    test('Calls POST /paper-trading/positions/{id}/close and verifies success', () async {
      final client = MockClient((req) async {
        expect(req.method, equals('POST'));
        expect(req.url.path, endsWith('/paper-trading/positions/PAPER-101/close'));
        return http.Response(
          jsonEncode({'success': true, 'position_id': 'PAPER-101'}),
          200,
        );
      });

      final repo = PaperTradingRepository(client: client);
      final res = await repo.closePosition('PAPER-101', exitPrice: 105.0);
      expect(res['success'], isTrue);
    });
  });

  group('STAGE-09B-1 PositionDetailScreen Source Safety & Actions', () {
    testWidgets('1, 2, 3. PAPER vs LIVE vs UNKNOWN source gating', (tester) async {
      final actions = _FakePaperActions();

      for (final source in [PositionSource.live, PositionSource.unknown]) {
        await tester.pumpWidget(
          MaterialApp(
            theme: AppTheme.darkTheme,
            home: PositionDetailScreen(
              key: ValueKey(source),
              position: _samplePosition(),
              source: source,
              paperActions: actions,
            ),
          ),
        );
        await tester.pumpAndSettle();

        for (final label in ['Exit', 'Exit Half', 'Modify SL', 'Modify Target']) {
          final btn = tester.widget<OutlinedButton>(
            find.widgetWithText(OutlinedButton, label),
          );
          expect(btn.onPressed, isNull);
        }
      }

      expect(actions.exitCalls, equals(0));
      expect(actions.halfCalls, equals(0));
      expect(actions.slCalls, equals(0));
      expect(actions.targetCalls, equals(0));
    });

    testWidgets('4, 5, 11. Exit confirmation persists and cancellation does not modify', (tester) async {
      final actions = _FakePaperActions();

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: PositionDetailScreen(
            position: _samplePosition(),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Cancel exit dialog
      await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Cancel'));
      await tester.pumpAndSettle();
      expect(actions.exitCalls, equals(0));
      expect(find.text('PAPER POSITION • Status: OPEN'), findsOneWidget);

      // Confirm exit
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit'));
      await tester.pumpAndSettle();
      expect(actions.exitCalls, equals(1));
      expect(find.text('PAPER POSITION • Status: CLOSED'), findsOneWidget);
      expect(find.text('Paper position TCS.NS closed.'), findsOneWidget);
    });

    testWidgets('6. Exit Half respects quantity constraints (disabled when qty < 2, works when qty >= 2)', (tester) async {
      final actions = _FakePaperActions();

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: PositionDetailScreen(
            key: const ValueKey('qty1'),
            position: _samplePosition(qty: 1),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();
      final disabledHalf = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Exit Half'),
      );
      expect(disabledHalf.onPressed, isNull);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: PositionDetailScreen(
            key: const ValueKey('qty10'),
            position: _samplePosition(qty: 10),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Exit Half'));
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit Half'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit Half'));
      await tester.pumpAndSettle();

      expect(actions.halfCalls, equals(1));
      expect(find.text('5 shares'), findsOneWidget);
    });

    testWidgets('7 & 8. Modify SL and Modify Target validate and persist', (tester) async {
      final actions = _FakePaperActions();

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.darkTheme,
          home: PositionDetailScreen(
            position: _samplePosition(),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Modify SL (CMP is 105.0, BUY SL must be < 105.0)
      await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Modify SL'));
      await tester.tap(find.widgetWithText(OutlinedButton, 'Modify SL'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '120');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(find.text('BUY Stop Loss must be below CMP.'), findsOneWidget);
      expect(actions.slCalls, equals(0));

      await tester.enterText(find.byType(TextField), '98');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(actions.slCalls, equals(1));
      expect(find.text('₹98.00'), findsOneWidget);

      // Modify Target
      await tester.tap(find.widgetWithText(OutlinedButton, 'Modify Target'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '125');
      await tester.tap(find.text('Save'));
      await tester.pumpAndSettle();
      expect(actions.targetCalls, equals(1));
      expect(find.text('₹125.00'), findsOneWidget);
    });

    testWidgets('9, 10, 13. API failure avoids false success, duplicate requests prevented, Light/Dark themes work', (tester) async {
      final completer = Completer<PositionModel>();
      final actions = _FakePaperActions(exitCompleter: completer);

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.lightTheme,
          home: PositionDetailScreen(
            position: _samplePosition(),
            source: PositionSource.paper,
            paperActions: actions,
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.ensureVisible(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.tap(find.widgetWithText(OutlinedButton, 'Exit'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Confirm Exit'));
      await tester.pump();

      // While in flight, buttons are disabled to prevent duplicate requests
      final duringFlightBtn = tester.widget<OutlinedButton>(
        find.widgetWithText(OutlinedButton, 'Exit'),
      );
      expect(duringFlightBtn.onPressed, isNull);
      expect(actions.exitCalls, equals(1));

      completer.completeError(Exception('Network timeout'));
      await tester.pumpAndSettle();

      expect(find.text('Network timeout'), findsOneWidget);
      expect(find.textContaining('closed.'), findsNothing);
      expect(find.text('PAPER POSITION • Status: OPEN'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });
}
