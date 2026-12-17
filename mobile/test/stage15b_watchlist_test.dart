import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/watchlist_repository.dart';
import 'package:mobile/presentation/screens/stock_detail/stock_detail_screen.dart';

ScanResultModel _buildTestStock() {
  return ScanResultModel.fromJson({
    'symbol': 'RELIANCE.NS',
    'company': 'Reliance Industries Ltd',
    'sector': 'Energy',
    'signal': 'BUY',
    'confidence': 82.0,
    'ltp': 2950.0,
    'entry': 2945.0,
    'stop_loss': 2890.0,
    'target': 3080.0,
  });
}

void main() {
  test('WatchlistRepository fetches and toggles normalized symbols', () async {
    var stored = ['RELIANCE', 'TCS'];
    final client = MockClient((req) async {
      if (req.method == 'GET' && req.url.path.endsWith('/watchlists')) {
        return http.Response(
          json.encode({
            'status': 'ok',
            'watchlists': [
              {'id': 'default', 'is_default': true, 'symbols': stored},
            ],
          }),
          200,
        );
      }
      if (req.method == 'PUT' && req.url.path.endsWith('/watchlists/default')) {
        final body = json.decode(req.body) as Map<String, dynamic>;
        stored = List<String>.from(body['symbols'] as List<dynamic>);
        return http.Response(
          json.encode({
            'status': 'ok',
            'watchlist': {'id': 'default', 'is_default': true, 'symbols': stored},
          }),
          200,
        );
      }
      return http.Response('Not found', 404);
    });

    final repo = WatchlistRepository();
    final initial = await repo.fetchDefaultWatchlistSymbols(
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(initial, ['RELIANCE', 'TCS']);

    // Toggle RELIANCE.NS -> removes RELIANCE
    final afterRemove = await repo.toggleSymbol(
      'RELIANCE.NS',
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(afterRemove, isFalse);
    expect(stored, ['TCS']);

    // Toggle INFY.NS -> adds INFY
    final afterAdd = await repo.toggleSymbol(
      'INFY.NS',
      client: client,
      baseUrl: 'http://127.0.0.1:8000/api/v1',
    );
    expect(afterAdd, isTrue);
    expect(stored, ['TCS', 'INFY']);
  });

  testWidgets('StockDetailScreen toggles Watchlist star when handler provided', (
    tester,
  ) async {
    var saved = false;
    await tester.pumpWidget(
      MaterialApp(
        home: StockDetailScreen(
          result: _buildTestStock(),
          watchlistStatusLoader: (_) async => saved,
          watchlistToggleHandler: (_) async {
            saved = !saved;
            return saved;
          },
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byIcon(Icons.star_border), findsOneWidget);
    await tester.tap(find.byIcon(Icons.star_border));
    await tester.pumpAndSettle();

    expect(find.byIcon(Icons.star), findsOneWidget);
    expect(find.text('RELIANCE.NS added to Watchlist'), findsOneWidget);
  });

  testWidgets('StockDetailScreen parses Breakdown fallback and avoids double bullets', (
    tester,
  ) async {
    final stock = ScanResultModel.fromJson({
      'symbol': 'TATAPOWER.NS',
      'company': 'TATAPOWER',
      'sector': 'Energy',
      'signal': 'EARLY SELL',
      'confidence': 85.4,
      'score': 69.0,
      'ltp': 410.0,
      'why_selected': [
        '• Bearish Structure (LH + LL) detected.',
        '📊 Breakdown\nTrend: 0.00\nMomentum: 6.25\nStructure: 12.50\nVolume: N/A',
      ],
    });
    await tester.pumpWidget(MaterialApp(home: StockDetailScreen(result: stock)));
    await tester.pumpAndSettle();

    expect(find.text('• Bearish Structure (LH + LL) detected.'), findsOneWidget);
    expect(find.textContaining('• •'), findsNothing);
    expect(find.text('Trend Score'), findsOneWidget);
    expect(find.text('Momentum Score'), findsOneWidget);
    expect(find.text('Structure Score'), findsOneWidget);
  });
}
