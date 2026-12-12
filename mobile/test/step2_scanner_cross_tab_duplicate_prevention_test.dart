import 'package:flutter_test/flutter_test.dart';
import 'package:mobile/data/models/scan_result_model.dart';
import 'package:mobile/presentation/screens/scanner/scanner_screen.dart';

ScanResultModel _makeResult({
  required String symbol,
  String signal = 'BUY',
  double score = 75.0,
  double confidence = 70.0,
  String trend = 'BULLISH',
  String volume = '1.5M',
  String sector = 'IT',
  String riskReward = '1:2.0',
}) {
  return ScanResultModel.fromJson({
    'Symbol': symbol,
    'Company': symbol,
    'Sector': sector,
    'Price': 1000.0,
    'Signal': signal,
    'Score': score,
    'Raw Score': score,
    'Confidence': confidence,
    'Trend': trend,
    'Volume': volume,
    'Risk Reward': riskReward,
    'RS Score': 70.0,
    'Entry': 1000.0,
    'Stop Loss': 970.0,
    'Target 1': 1060.0,
    'Target 2': 1090.0,
    'Target 3': 1120.0,
    'Trade Grade': 'A',
    'Risk Grade': 'LOW',
    'Timestamp': 'LIVE',
  });
}

void main() {
  group('STEP 2 — Scanner Cross-Tab Duplicate Prevention', () {
    test('1. Normalizes symbol identity across case, whitespace, and exchange prefixes/suffixes', () {
      expect(ScannerScreen.normalizeSymbol('reliance.ns'), equals('RELIANCE'));
      expect(ScannerScreen.normalizeSymbol('  RELIANCE.BO  '), equals('RELIANCE'));
      expect(ScannerScreen.normalizeSymbol('NSE:RELIANCE.NS'), equals('RELIANCE'));
      expect(ScannerScreen.normalizeSymbol('bse:tcs'), equals('TCS'));
      expect(ScannerScreen.normalizeSymbol('   '), equals(''));
    });

    test('2. Duplicate symbols within Swing results are eliminated across all Swing-derived tabs', () {
      final swing = [
        _makeResult(symbol: 'RELIANCE.NS', signal: 'BUY', score: 88.0, trend: 'BREAKOUT', volume: '2.5M'),
        _makeResult(symbol: ' reliance ', signal: 'BUY', score: 82.0, trend: 'BREAKOUT', volume: '2.1M'),
        _makeResult(symbol: 'NSE:RELIANCE.BO', signal: 'BUY', score: 79.0, trend: 'BULLISH', volume: '1.9M'),
        _makeResult(symbol: 'INFY.NS', signal: 'SELL', score: 76.0, trend: 'BEARISH', volume: '1.2M'),
      ];

      final datasets = ScannerScreen.buildTabDatasets(swingResults: swing);
      expect(datasets.swingList.map((e) => e.symbol).toList(), equals(['RELIANCE.NS', 'INFY.NS']));
      expect(datasets.volumeList.map((e) => e.symbol).toList(), equals(['RELIANCE.NS', 'INFY.NS']));
      expect(datasets.breakoutList.map((e) => e.symbol).toList(), equals(['RELIANCE.NS']));
      expect(datasets.todaysBestList.map((e) => e.symbol).toList(), equals(['RELIANCE.NS', 'INFY.NS']));
      expect(datasets.swingList.first.score, equals(88.0));
    });

    test('3. Duplicate symbols within Intraday results are eliminated', () {
      final intraday = [
        _makeResult(symbol: 'SBIN.NS', signal: 'BUY', score: 80.0),
        _makeResult(symbol: 'sbin', signal: 'BUY', score: 74.0),
        _makeResult(symbol: 'HDFCBANK.NS', signal: 'SELL', score: 77.0),
      ];

      final datasets = ScannerScreen.buildTabDatasets(intradayResults: intraday);
      expect(datasets.intradayList.map((e) => e.symbol).toList(), equals(['SBIN.NS', 'HDFCBANK.NS']));
    });

    test('4. Same symbol appears independently in both Swing and Intraday datasets', () {
      final swing = [_makeResult(symbol: 'TCS.NS', signal: 'BUY', score: 84.0)];
      final intraday = [_makeResult(symbol: 'tcs', signal: 'SELL', score: 72.0)];

      final datasets = ScannerScreen.buildTabDatasets(
        swingResults: swing,
        intradayResults: intraday,
      );

      expect(datasets.swingList.length, equals(1));
      expect(datasets.intradayList.length, equals(1));
      expect(datasets.swingList.first.signal, equals('BUY'));
      expect(datasets.intradayList.first.signal, equals('SELL'));
    });

    test('5. Overlapping High Volume and Breakout classifications are both preserved', () {
      final swing = [
        _makeResult(
          symbol: 'TATAMOTORS.NS',
          signal: 'BUY',
          trend: 'BREAKOUT',
          volume: '3.2M',
          score: 90.0,
        ),
      ];

      final datasets = ScannerScreen.buildTabDatasets(swingResults: swing);
      expect(datasets.swingList.map((e) => e.symbol).toList(), equals(['TATAMOTORS.NS']));
      expect(datasets.volumeList.map((e) => e.symbol).toList(), equals(['TATAMOTORS.NS']));
      expect(datasets.breakoutList.map((e) => e.symbol).toList(), equals(['TATAMOTORS.NS']));
      expect(datasets.todaysBestList.map((e) => e.symbol).toList(), equals(['TATAMOTORS.NS']));
    });

    test('6. User Watchlist entries are preserved across normalized symbol formats', () {
      final swing = [
        _makeResult(symbol: 'ICICIBANK.NS', signal: 'WATCH', trend: 'SIDEWAYS', volume: 'N/A'),
        _makeResult(symbol: 'icicibank', signal: 'WATCH', trend: 'SIDEWAYS', volume: 'N/A'),
        _makeResult(symbol: 'AXISBANK.NS', signal: 'BUY', trend: 'BULLISH', volume: '1.1M'),
      ];

      final datasets = ScannerScreen.buildTabDatasets(
        swingResults: swing,
        heldSymbols: {'icicibank'},
        pendingOrderSymbols: {'NSE:AXISBANK.NS'},
      );

      expect(
        datasets.watchlistList.map((e) => e.symbol).toList(),
        equals(['ICICIBANK.NS', 'AXISBANK.NS']),
      );
    });

    test('7. BUY, SELL, and WATCH visibility is preserved without mutation', () {
      final swing = [
        _makeResult(symbol: 'A.NS', signal: 'BUY'),
        _makeResult(symbol: 'B.NS', signal: 'SELL'),
        _makeResult(symbol: 'C.NS', signal: 'WATCH'),
        _makeResult(symbol: 'D.NS', signal: 'READY'),
        _makeResult(symbol: 'E.NS', signal: 'EARLY SELL'),
      ];

      final datasets = ScannerScreen.buildTabDatasets(swingResults: swing);
      expect(
        datasets.swingList.map((e) => e.signal).toList(),
        equals(['BUY', 'SELL', 'WATCH', 'READY', 'EARLY SELL']),
      );
      expect(
        datasets.todaysBestList.map((e) => e.symbol).toList(),
        equals(['A.NS', 'B.NS', 'C.NS', 'D.NS', 'E.NS']),
      );
    });

    test('8. Empty and null datasets are handled safely without errors', () {
      final nullDatasets = ScannerScreen.buildTabDatasets(
        swingResults: null,
        intradayResults: null,
      );
      expect(nullDatasets.swingList, isEmpty);
      expect(nullDatasets.intradayList, isEmpty);
      expect(nullDatasets.volumeList, isEmpty);
      expect(nullDatasets.breakoutList, isEmpty);
      expect(nullDatasets.watchlistList, isEmpty);
      expect(nullDatasets.todaysBestList, isEmpty);

      final emptySymbolDatasets = ScannerScreen.buildTabDatasets(
        swingResults: [_makeResult(symbol: '   ')],
        intradayResults: const [],
      );
      expect(emptySymbolDatasets.swingList, isEmpty);
      expect(emptySymbolDatasets.intradayList, isEmpty);
    });
  });
}
