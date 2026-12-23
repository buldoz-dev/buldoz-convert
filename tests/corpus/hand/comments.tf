# hash comment
// slash comment
/* block
   comment */
resource "aws_sqs_queue" "jobs" { # trailing hash
  name = "jobs" // trailing slash
  /* inline */ visibility_timeout_seconds = 60
  tags = {
    # inside object
    a = 1 /* after */
    // another
    b = 2
  }
  list = [
    1, # one
    2, // two
  ]
}
