import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/data/repositories/stock_ohlcv_repository.dart';
import 'package:mobile/presentation/screens/stock_detail/stock_detail_screen.dart';

void main() {
  ScanResultModel makeResult() => ScanResultModel(
        symbol: 'INFY.NS',
        company: 'Infosys Ltd.',
        sector: 'IT',
        signal: 'BUY',
        price: 1870.0,
        entry: 1870.0,
        stopLoss: 1820.0,
        target1: 1950.0,
        confidence: 91.0,
        trend: 'BULLISH',
        volume: '1.8x',
        riskReward: '1:1.6',
        tradeGrade: 'A',
        riskGrade: 'LOW',
        timestamp: '2026-12-17T10:00:00Z',
      );

  group('Stage-15A — StockOhlcvRepository & StockDetailScreen Live Chart', () {
    testWidgets('Loads OHLCV candles from repository and supports timeframe switch', (tester) async {
      final requestedTfs = <String>[];
      final client = MockClient((req) async {
        expect(req.url.path, '/api/v1/stocks/INFY.NS/ohlcv');
        final tf = req.url.queryParameters['timeframe'] ?? '';
        requestedTfs.add(tf);
        final candles = List.generate(
          25,
          (i) => {
            'timestamp': DateTime(2026, 12, 1).add(Duration(days: i)).toIso8601String(),
            'open': 1800.0 + i,
            'high': 1815.0 + i,
            'low': 1795.0 + i,
            'close': 1810.0 + i,
            'volume': 100000 + i * 1000,
          },
        );
        return http.Response(
          jsonEncode({'status': 'ok', 'symbol': 'INFY.NS', 'count': candles.length, 'candles': candles}),
          200,
        );
      });

      final repo = StockOhlcvRepository();
      await tester.pumpWidget(
        MaterialApp(
          home: StockDetailScreen(
            result: makeResult(),
            ohlcvLoader: (sym, tf) => repo.fetchOhlcv(sym, tf, client: client),
          ),
        ),
      );
      await tester.pumpAndSettle();

      expect(requestedTfs, ['Daily']);
      expect(find.text('CHART DATA UNAVAILABLE'), findsNothing);

      await tester.tap(find.text('15m'));
      await tester.pumpAndSettle();
      expect(requestedTfs, ['Daily', '15m']);
    });

    test('Empty candles and HTTP 503 behave honestly', () async {
      final emptyClient = MockClient(
        (_) async => http.Response(jsonEncode({'status': 'ok', 'candles': []}), 200),
      );
      final emptyRes = await StockOhlcvRepository().fetchOhlcv(
        'TCS.NS',
        'Daily',
        client: emptyClient,
      );
      expect(emptyRes, isEmpty);

      final errClient = MockClient((_) async => http.Response('error', 503));
      expect(
        () => StockOhlcvRepository().fetchOhlcv('TCS.NS', 'Daily', client: errClient),
        throwsException,
      );
    });
  });
}
