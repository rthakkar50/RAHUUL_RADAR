import 'dart:convert';
import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import '../../core/network/api_config.dart';
import '../models/journal_model.dart';

class JournalRepository {
  final http.Client? client;

  JournalRepository({this.client});

  Future<http.Response> _get(Uri url, {Map<String, String>? headers}) {
    final c = client;
    if (c != null) {
      return c.get(url, headers: headers);
    }
    return http.get(url, headers: headers);
  }

  Future<JournalResponseModel> getJournal({int limit = 100}) async {
    final journalUrl = '${ApiConfig.baseUrl}/journal?limit=$limit';
    debugPrint(
      '[JournalRepository] GET /journal?limit=$limit (timeout=${ApiConfig.timeoutSeconds}s)',
    );

    try {
      final response = await _get(
        Uri.parse(journalUrl),
        headers: ApiConfig.defaultHeaders(),
      ).timeout(const Duration(seconds: ApiConfig.timeoutSeconds));

      debugPrint(
        '[JournalRepository] GET /journal status=${response.statusCode}',
      );

      if (response.statusCode == 200) {
        final Map<String, dynamic> data = json.decode(response.body);
        return JournalResponseModel.fromJson(data);
      } else {
        throw Exception(
          'Failed to load journal. Status: ${response.statusCode}',
        );
      }
    } on TimeoutException {
      debugPrint('[JournalRepository] GET /journal failed: TimeoutException');
      throw Exception('Journal request timed out. Please check server status.');
    } catch (e) {
      debugPrint('[JournalRepository] GET /journal failed: ${e.runtimeType}');
      throw Exception('Failed to load journal (${e.runtimeType}).');
    }
  }
}
