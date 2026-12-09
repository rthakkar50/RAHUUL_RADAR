import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/repositories/journal_repository.dart';
import 'package:mobile/presentation/screens/journal/journal_screen.dart';

Map<String, dynamic> _tradeJson({
  required String id,
  required String symbol,
  required String tradeDate,
  String signal = 'BUY',
  double pnl = 100.0,
  String result = 'WIN',
}) {
  return {
    'id': id,
    'symbol': symbol,
    'signal': signal,
    'entry_price': 1000.0,
    'exit_price': pnl >= 0 ? 1010.0 : 990.0,
    'sl': 980.0,
    'target': 1020.0,
    'qty': 10,
    'pnl': pnl,
    'pnl_pct': pnl >= 0 ? 1.0 : -1.0,
    'r_multiple': pnl >= 0 ? '+1.0R' : '-1.0R',
    'trade_date': tradeDate,
    'duration': '30m',
    'result': result,
    'exit_reason': result == 'WIN' ? 'TARGET' : 'SL',
    'ai_score': 88.0,
    'confidence': 90.0,
    'trend': 'UP',
    'momentum': 'STRONG',
    'volume': 'HIGH',
    'structure': 'BREAKOUT',
  };
}

String _journalPayload(List<Map<String, dynamic>> trades) {
  return jsonEncode({
    'trades': trades,
    'analytics': {
      'total_trades': trades.length,
      'winning_trades': trades.where((t) => (t['pnl'] as num) > 0).length,
      'losing_trades': trades.where((t) => (t['pnl'] as num) < 0).length,
      'win_rate': 50.0,
      'average_profit': 100.0,
      'average_loss': -100.0,
      'profit_factor': 1.5,
      'average_hold_time': '30m',
      'daily_pnl': [],
      'monthly_pnl': [],
    },
    'timestamp': 1700000000.0,
  });
}

void main() {
  final fixedNow = DateTime(2026, 12, 9, 14, 0);

  testWidgets('1. TODAY shows only today trades and never substitutes older trades when empty', (tester) async {
    final mockClient = MockClient((_) async {
      return http.Response(
        _journalPayload([
          _tradeJson(id: 'T_YEST', symbol: 'YESTERDAY_SYM', tradeDate: '2026-12-08', pnl: 250.0, result: 'WIN'),
          _tradeJson(id: 'T_OLD', symbol: 'OLDER_MONTH_SYM', tradeDate: '2026-11-15', pnl: -150.0, result: 'LOSS'),
        ]),
        200,
      );
    });

    await tester.pumpWidget(
      MaterialApp(
        home: JournalScreen(
          repository: JournalRepository(client: mockClient),
          nowProvider: () => fixedNow,
        ),
      ),
    );
    await tester.pumpAndSettle();

    // ALL shows both older trades
    expect(find.text('YESTERDAY_SYM'), findsOneWidget);
    expect(find.text('OLDER_MONTH_SYM'), findsOneWidget);

    // Switch to TODAY -> must show truthful empty state, NOT yesterday or older trades
    await tester.tap(find.text('TODAY'));
    await tester.pumpAndSettle();
    expect(find.text('No trades today'), findsOneWidget);
    expect(find.text('YESTERDAY_SYM'), findsNothing);
    expect(find.text('OLDER_MONTH_SYM'), findsNothing);
  });

  testWidgets('2. TODAY, WEEK, MONTH, WIN, LOSS filters work accurately', (tester) async {
    final mockClient = MockClient((_) async {
      return http.Response(
        _journalPayload([
          _tradeJson(id: 'T1', symbol: 'TODAY_WIN', tradeDate: '2026-12-09', pnl: 300.0, result: 'WIN'),
          _tradeJson(id: 'T2', symbol: 'WEEK_LOSS', tradeDate: '2026-12-06', pnl: -120.0, result: 'LOSS'),
          _tradeJson(id: 'T3', symbol: 'PREV_MONTH', tradeDate: '2026-11-20', pnl: 400.0, result: 'WIN'),
        ]),
        200,
      );
    });

    await tester.pumpWidget(
      MaterialApp(
        home: JournalScreen(
          repository: JournalRepository(client: mockClient),
          nowProvider: () => fixedNow,
        ),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('TODAY'));
    await tester.pumpAndSettle();
    expect(find.text('TODAY_WIN'), findsOneWidget);
    expect(find.text('WEEK_LOSS'), findsNothing);
    expect(find.text('PREV_MONTH'), findsNothing);

    await tester.tap(find.text('WEEK'));
    await tester.pumpAndSettle();
    expect(find.text('TODAY_WIN'), findsOneWidget);
    expect(find.text('WEEK_LOSS'), findsOneWidget);
    expect(find.text('PREV_MONTH'), findsNothing);

    await tester.tap(find.text('MONTH'));
    await tester.pumpAndSettle();
    expect(find.text('TODAY_WIN'), findsOneWidget);
    expect(find.text('WEEK_LOSS'), findsOneWidget);
    expect(find.text('PREV_MONTH'), findsNothing);

    await tester.tap(find.text('WIN'));
    await tester.pumpAndSettle();
    expect(find.text('TODAY_WIN'), findsOneWidget);
    expect(find.text('PREV_MONTH'), findsOneWidget);
    expect(find.text('WEEK_LOSS'), findsNothing);

    await tester.tap(find.text('LOSS'));
    await tester.pumpAndSettle();
    expect(find.text('WEEK_LOSS'), findsOneWidget);
    expect(find.text('TODAY_WIN'), findsNothing);
  });

  testWidgets('3. Loading, error, refresh states and zero raw exception/stacktrace logs', (tester) async {
    final originalDebugPrint = debugPrint;
    final capturedLogs = <String>[];
    debugPrint = (String? message, {int? wrapWidth}) {
      if (message != null) capturedLogs.add(message);
    };
    try {
      int calls = 0;
      final completer = Completer<http.Response>();
      final mockClient = MockClient((_) async {
        calls++;
        if (calls == 1) {
          return completer.future;
        }
        return http.Response(_journalPayload([_tradeJson(id: 'T_OK', symbol: 'REFRESHED_SYM', tradeDate: '2026-12-09')]), 200);
      });

      await tester.pumpWidget(
        MaterialApp(
          home: JournalScreen(
            repository: JournalRepository(client: mockClient),
            nowProvider: () => fixedNow,
          ),
        ),
      );
      await tester.pump();
      expect(find.text('Loading Trade Journal...'), findsOneWidget);

      completer.complete(http.Response('{"detail":"SECRET_BACKEND_STACKTRACE_TOKEN"}', 500));
      await tester.pumpAndSettle();
      expect(find.text('Failed to load journal'), findsOneWidget);
      expect(find.text('Retry'), findsOneWidget);

      // Retry refreshes cleanly
      await tester.tap(find.text('Retry'));
      await tester.pumpAndSettle();
      expect(find.text('REFRESHED_SYM'), findsOneWidget);

      final allLogs = capturedLogs.join('\n');
      expect(allLogs.contains('SECRET_BACKEND_STACKTRACE_TOKEN'), isFalse);
      expect(allLogs.contains('STACKTRACE'), isFalse);
      expect(allLogs.contains('#0 '), isFalse);
    } finally {
      debugPrint = originalDebugPrint;
    }
  });
}
