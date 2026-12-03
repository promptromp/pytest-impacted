//! Whether ruff's parser can read a source on the stack it runs on.
//!
//! ruff 0.17 dropped its parser's recursion limit (202 levels until then; the stack growth that replaced it is an
//! opt-in feature, astral-sh/ruff#29505, that would take memory without bound instead), so a source nested deeply
//! enough overflows the thread's stack and kills the host process. A source this cannot clear is handed back to
//! the Python side, as one ruff rejects is.
//!
//! The bound is one rule about tokens, not a copy of ruff's grammar. Every level the parser recurses opens on a
//! token of its logical line: an opening bracket, a prefix operator or `**`, a keyword. So a logical line's levels
//! open at a point are at most its tokens so far, less those no level opens on: operands, separators, an operator
//! that follows an operand (a binary one, which ruff parses in a loop: `a + b + ...` is no deeper for its length,
//! as `**`, which nests to the right, is), and what a closing bracket closes, back to its opening one (`f()()...`).
//! Plus the indent depth, a block one level each. A binary operator still takes stack, climbing at most every
//! precedence level once between two counted tokens; so measured on an Apple Silicon release build, a counted
//! token took at most 6.4 KiB (`(a or a and a == a | a ^ a & a << a + a * (...))`), an indent level 1 KiB.
//! A false count only hands a file back: the Python side reads it, slower.

use ruff_python_ast::token::TokenKind;
use ruff_python_parser::{lexer, Mode};

/// The deepest a source may nest on a pool thread (`STACK`, 256 MiB): about 26 MiB as measured, a tenth.
pub(crate) const IN_POOL: usize = 4_096;

/// The deepest a source may nest on any other thread (rayon's global pool, 2 MiB, when the pool cannot be built):
/// about 820 KiB as measured.
pub(crate) const ELSEWHERE: usize = 128;

/// Whether `source` nests no deeper than `limit`, counted as the module docstring says. A source no longer than
/// `limit` bytes always does (each token counted is at least a byte), unlexed: most files.
pub(crate) fn shallow_enough(source: &str, limit: usize) -> bool {
    if source.len() <= limit {
        return true;
    }
    let mut lexer = lexer::lex(source, Mode::Module);
    let mut indent = 0usize;
    // Levels open in the logical line, and their count before each bracket still open.
    let mut open = 0usize;
    let mut brackets: Vec<usize> = Vec::new();
    let mut after_operand = false;
    loop {
        let kind = lexer.next_token();
        match kind {
            TokenKind::EndOfFile => return true,
            TokenKind::Newline => {
                (open, after_operand) = (0, false);
                brackets.clear();
            }
            TokenKind::Indent => indent += 1,
            TokenKind::Dedent => indent = indent.saturating_sub(1),
            TokenKind::NonLogicalNewline | TokenKind::Comment => {}
            _ if opens(kind) => {
                brackets.push(open);
                (open, after_operand) = (open + 1, false);
            }
            _ if closes(kind) => {
                if let Some(before) = brackets.pop() {
                    open = before;
                }
                after_operand = true;
            }
            _ if is_operand(kind) => after_operand = true,
            _ if after_operand && is_binary(kind) => after_operand = false,
            TokenKind::Comma | TokenKind::Colon => after_operand = false,
            _ => (open, after_operand) = (open + 1, false),
        }
        if indent + open > limit {
            return false;
        }
    }
}

fn opens(kind: TokenKind) -> bool {
    matches!(
        kind,
        TokenKind::Lpar
            | TokenKind::Lsqb
            | TokenKind::Lbrace
            | TokenKind::FStringStart
            | TokenKind::TStringStart
    )
}

fn closes(kind: TokenKind) -> bool {
    matches!(
        kind,
        TokenKind::Rpar
            | TokenKind::Rsqb
            | TokenKind::Rbrace
            | TokenKind::FStringEnd
            | TokenKind::TStringEnd
    )
}

fn is_operand(kind: TokenKind) -> bool {
    matches!(
        kind,
        TokenKind::Identifier
            | TokenKind::Int
            | TokenKind::Float
            | TokenKind::Complex
            | TokenKind::String
            | TokenKind::FStringMiddle
            | TokenKind::TStringMiddle
            | TokenKind::Ellipsis
            | TokenKind::None
            | TokenKind::True
            | TokenKind::False
    )
}

/// An operator that, after an operand, joins it to the next one in a loop of ruff's parser. `**` is not one.
fn is_binary(kind: TokenKind) -> bool {
    matches!(
        kind,
        TokenKind::Plus
            | TokenKind::Minus
            | TokenKind::Star
            | TokenKind::Slash
            | TokenKind::DoubleSlash
            | TokenKind::Percent
            | TokenKind::At
            | TokenKind::LeftShift
            | TokenKind::RightShift
            | TokenKind::Amper
            | TokenKind::Vbar
            | TokenKind::CircumFlex
            | TokenKind::Less
            | TokenKind::Greater
            | TokenKind::EqEqual
            | TokenKind::NotEqual
            | TokenKind::LessEqual
            | TokenKind::GreaterEqual
            | TokenKind::Dot
            | TokenKind::And
            | TokenKind::Or
            | TokenKind::In
            | TokenKind::Is
            | TokenKind::Not
    )
}
